# Ambientes {: #environments }

Um ambiente é uma cópia com nome do modelo governado de uma organização. Fisicamente, a cópia é um esquema PostgreSQL à parte, um esquema de verdade com nenhuma coluna discriminadora e nenhum prefixo. Por isso toda consulta de repositório existente está correta dentro de um ambiente sem ser reescrita, e um predicado esquecido não consegue deixar as linhas de um ambiente serem lidas a partir de outro.

Toda organização começa com um ambiente chamado `prod`. Ele não pode ser excluído nem renomeado.
Uma requisição que não nomeia ambiente algum é servida por `prod`; uma requisição que nomeia um ambiente inexistente
é recusada.

Ambientes estão disponíveis para organizações em um plano pago.

Para preencher um ambiente que não é de produção com dados seguros de usar, veja [Criar ambientes de teste](test-data.md).

## Nomes de ambiente {: #environment-names }

Um nome precisa corresponder a `[a-z][a-z0-9_]{1,31}`: de dois a trinta e dois caracteres entre letras minúsculas, dígitos e sublinhados, começando por uma letra. `prod` e nomes que começam com `pg_` são recusados. O comprimento máximo para uma organização depende do id dela. O PostgreSQL trunca em silêncio um identificador com mais de 63 bytes, e o limite protege contra o nome de esquema mais longo que um ambiente deriva.

## Estágios {: #stages }

Todo ambiente declara um de quatro estágios: produção, pré-produção, teste e desenvolvimento. `prod` começa como produção, e um ambiente novo começa como desenvolvimento. Qualquer número de ambientes pode compartilhar um estágio, então você pode ter vários ambientes de produção, um por região, por exemplo.

Use pré-produção para um ambiente que espelha a produção. Ele guarda o mesmo modelo, e suas fontes costumam estar vinculadas a espelhos da produção. Depure incidentes de produção ali.

O estágio é um rótulo para relatórios e exibição. Ele nunca muda o que alguém pode fazer. Isso vem apenas das funções atribuídas no ambiente. Você vê o estágio ao lado do nome de cada ambiente no seletor de ambientes. Os relatórios de uso, saúde das consultas, negação de políticas e custo podem ser filtrados e agrupados por ele. O log de auditoria e as exportações de catálogo e de linhagem também o carregam, para que um catálogo a jusante distinga os ativos de produção dos demais.

Mude um estágio na coluna Stage da página Ambientes, ou pela API:

```bash
curl -X PATCH https://provisa.example.com/admin/orgs/acme/environments/eu_prod \
  -H 'Content-Type: application/json' \
  -d '{"stage": "production"}'
```

O criador de um ambiente pode mudar o estágio dele, e um org admin também. Cada mudança é registrada no log de auditoria com o estágio que ela substituiu.

## Status {: #status }

O status de um ambiente diz se o modelo dele pode responder a consultas:

| Status | Significado |
| --- | --- |
| `absent` | Ele não contém nenhuma fonte, então não há nada a vincular. |
| `inert` | O modelo está presente e nenhuma de suas fontes está vinculada. Suas tabelas não retornam dados até que você vincule uma. |
| `ready` | Pelo menos uma fonte está vinculada. O número de fontes não vinculadas aparece ao lado. |

A página Ambientes mostra o status de cada ambiente, e o seletor de ambientes marca os inertes. `provisa env list` e `provisa env show` o exibem. A API retorna `status`, `source_count` e `unbound_source_count` para cada ambiente:

```bash
curl https://provisa.example.com/admin/orgs/acme/environments
```

Para deixar pronto um ambiente inerte, vincule suas fontes (veja [Vínculos](#bindings)).

## O que uma cópia carrega {: #what-a-copy-carries }

Toda tabela do esquema da organização cai em exatamente uma classe. A classificação é uma lista de permissões: uma tabela acrescentada depois não viaja até que alguém nomeie a classe dela aqui, então esquecer uma tabela aparece como um teste vermelho.

| Classe | Tabelas | O que acontece na cópia |
| --- | --- | --- |
| CARRIED | domains, naming_rules, registered_tables, table_columns, relationships, metrics, roles, rls_rules, tags, tag_param_values, tag_assignments, glossary terms, materialized_views, calendars, api_endpoints, tracked_functions, tracked_webhooks, table_meta_links | Copiadas por inteiro |
| IDENTITY_ONLY | sources, api_sources, kafka_sources | Campos de identidade e governança viajam; valores de conexão ficam para trás (veja Vínculos) |
| SEEDED_AT_CREATION | roles, user_role_assignments | Copiadas apenas quando um ambiente é criado pela primeira vez; merges posteriores não as tocam |
| PARTIAL | org_settings | Copiadas por chave: configurações de governança viajam, chaves que nomeiam um destino externo ou runtime por ambiente ficam para trás |
| NEVER_SENSITIVE | org_secrets, user_directory | Nunca copiadas |
| NEVER_RUNTIME | mv_refresh_log, relationship_candidates, admin_audit_log, e outras | Nunca copiadas |

`SEEDED_AT_CREATION` existe porque um ambiente novo precisa de funções e atribuições, ou abre sem ninguém capaz de agir. Então funções e atribuições viajam uma vez, na criação, e depois cada ambiente guarda as suas. Um merge posterior nunca leva as atribuições de `prod` para um branch, nem as de um branch para `prod`. Quem tem qual função em um ambiente continua sendo decisão desse ambiente.

## Vínculos {: #bindings }

Vínculos são as colunas que dizem para onde uma fonte aponta de fato: `host`, `port`, `database`, `username` e as demais. Eles nunca viajam numa cópia. Um ambiente ainda não vinculado é marcado como `unbound` em vez de ficar em branco, porque um host vazio não é o mesmo que nenhum host, e o montador de conexões o leria como `localhost:5432`.

Um ambiente criado de qualquer forma exceto Unbound copia a conexão de cada fonte do seu pai,
exatamente como o pai a escreveu. Uma referência `${secret:...}` ou `${env:...}` é copiada como essa
referência, nunca resolvida. Após a criação a cópia é a linha própria do ambiente, editável na página
Fontes, e nada é resolvido por meio do pai quando o runtime do ambiente é construído.
O campo `binding` de cada fonte diz de onde veio sua conexão: `copied`, `own` (informada neste
ambiente) ou `unbound`. Editar uma conexão copiada a torna `own`. **Copiar novamente do pai**
(`POST /admin/orgs/{org}/environments/{name}/sources/recopy`) copia as conexões do pai de novo.
Um merge ou deploy não leva conexões, então uma fonte que ele introduz chega `unbound`.

## A projeção git {: #the-git-projection }

Toda escrita no modelo faz commit do resultado no branch git do ambiente. Fazer deploy de uma árvore exige uma chamada explícita. Um pull request mesclado no host git não faz o próprio deploy.

Cada entidade ganha um arquivo. O caminho é o endereço `provisa://` da entidade sem o esquema e a organização: `provisa://acme/sales/tables/Order` vira `sales/tables/Order.yaml`. Fontes vão para `sources/`, commands para `commands/` e métricas para `metrics/`. Linhas filhas que dependem de um pai (colunas, relacionamentos, regras de RLS) são gravadas dentro do arquivo do pai, sem arquivos próprios.

Commands e suas atribuições de tag sobrevivem à ida e volta. Uma tag em um command é roteada para o
arquivo do próprio command (`commands/<name>.yaml`); uma tag que não pertence a arquivo algum desaparece da
projeção e seria excluída na próxima implantação daquela árvore.

Nenhuma chave substituta chega a um arquivo. `registered_tables.id` é um inteiro autoincrementado, então o mesmo modelo recebe inteiros diferentes em dois ambientes, e um dump ingênuo daria diferença consigo mesmo. Toda chave substituta é descartada, e toda referência a uma é gravada como o caminho do destino.

A serialização é determinística. Chaves são emitidas em ordem alfabética, coleções filhas ordenadas por
seu endereço, e o estilo YAML é fixo. Dois ambientes contendo o mesmo modelo produzem
árvores byte-idênticas.

## Merge

Mesclar o modelo de um ambiente em outro atualiza por identidade: todo objeto que a origem tem é criado ou atualizado no destino. Objetos que a origem não tem mais só são removidos quando quem chama pede remoções explicitamente. Uma mesclagem é uma única transação, então se falhar no meio o destino fica como estava.

Antes de aplicar, chame o endpoint de prévia (`GET /admin/orgs/{org_id}/environments/{name}/merge-preview`) ou passe `dry_run: true`.
A prévia roda o mesmo caminho de código que o merge usa; é um endpoint `GET` para que um script de CI que
erre a flag não possa acidentalmente aplicar o merge que pretendia apenas inspecionar.

Um merge deixa os vínculos, funções e segredos do destino exatamente como estavam. Um ambiente de dev
não perde suas próprias conexões de banco de dados ao receber um modelo mais novo de prod. Prod não adquire
as concessões de dev.

### O que o relatório nomeia {: #what-the-report-names }

O relatório da mesclagem lista, por caminho, o que foi adicionado, alterado, removido e deixado como estava. Ele também nomeia os **conflitos**: objetos que os dois lados mudaram desde o último commit em comum. Um conflito é informado, e a origem vence, que é o que uma mesclagem num destino significa. O Provisa não oferece resolução de conflitos, marcadores de mesclagem nem escolha por objeto. A lista de conflitos vale como sinal de que duas pessoas estavam editando o mesmo objeto sem saber.

Quando os dois lados mudaram um objeto para o mesmo valor, eles concordam, e não há conflito. Quando os dois ambientes não têm nenhum ancestral em comum, a base no relatório é `None`, e uma lista de conflitos vazia significa que nada foi comparado, e não que nada colidiu.

A mesclagem chega como um único commit comprimido no branch do destino. A mensagem do commit é obrigatória e não pode ficar em branco, porque é o único relato do trabalho que esse commit representa. Os commits da origem ficam onde estão e ainda podem receber deploy por SHA depois.

## Pull

Fazer pull pega o que o remote contém para um ambiente e o torna o modelo. Ele não avança a branch
local diretamente; ele aplica a árvore buscada pelo caminho de implantação comum,
de modo que a mesma validação e auditoria que governam uma implantação manual governam um pull.

Como uma mesclagem, um pull informa o que sobrescreveu: objetos que a árvore que chega mudou e que o ambiente local também tinha mudado desde o último commit em comum das duas linhas. Uma mudança local que nunca foi commitada deixa o ambiente divergente (veja Histórico abaixo), e um pull a nomeia no relatório como uma mudança comum.

Um pull é recusado quando as duas linhas **divergiram**, ou seja, cada uma tem commits que a outra não tem. A recusa lista os objetos que os dois lados mexeram, para que quem precisa decidir qual trabalho fica saiba quais objetos olhar.

## Histórico {: #history }

Todo deploy avança o cursor do ambiente na sua própria linha de commits. Desfazer volta um commit, e refazer avança de novo em direção ao ponto de onde o desfazer partiu. Nenhum dos dois remove um commit. Voltar acrescenta uma posição e deixa o histórico como está.

Uma branch é semeada na ponta do ambiente do qual foi criada, então um desfazer para naquele
ponto de semeadura e não caminha para os commits do ambiente pai.

As flags `can_undo` e `can_redo` vêm com a resposta da lista de ambientes. As duas valem `false` quando a projeção não tem o commit que o model store nomeia, um estado que o desenho admite e chama de **divergente**. Um nó cujo armazenamento de repositório nunca recebeu um certo commit continua listando seus ambientes; só as respostas do histórico mudam.

## Mudar um modelo de produção {: #changing-a-production-model }

Mude um modelo de produção por implantação:

1. Faça a mudança em um ambiente de desenvolvimento e teste-a ali.
2. Promova-a. Faça o merge do ambiente no próximo, ou envie o branch dele e faça o merge de um pull request no seu host git.
3. Implante em produção. Faça o merge em `prod`, ou execute `provisa env deploy`. Se `prod` estiver [protegido](#protected-environments), outra pessoa aprova a solicitação antes.
4. Reinicie cada instância do Provisa que atende o modelo.

Esta é a prática suportada para produção. A reinicialização garante que a mudança vale em toda parte: cada processo começa de novo com o modelo implantado e não guarda nada do que construiu com o antigo.

```bash
provisa env merge --org acme --from dev --into prod --message "Mask customer email" --dry-run
provisa env merge --org acme --from dev --into prod --message "Mask customer email"
```

Reinicie com o comando da sua instalação:

| Instalação | Reinicialização |
| --- | --- |
| [Host Linux](install-host.md#operate) | `sudo systemctl restart provisa` |
| [Kubernetes](deployment.md#kubernetes-helm) | `kubectl rollout restart deployment/provisa-provisa --namespace provisa` |
| Instalador do macOS, instalador do Windows, AppImage do Linux ou `install.sh` | [`provisa restart`](deployment.md#cli-commands) |
| pip | Sem comando de reinicialização. Pressione Ctrl+C e execute [`provisa run`](cli.md) de novo |

### Mudar o modelo de um servidor em execução {: #changing-the-model-of-a-running-server }

Você também pode mudar o modelo enquanto o servidor está em execução, na interface de administração ou pela API de administração. Isso é suportado. Use para desenvolvimento, para avaliação e em um site que edita seu modelo diretamente. Um merge ou uma implantação chega a um servidor em execução da mesma forma.

Cada worker de cada instância tem a mudança dentro do intervalo de propagação, 2 segundos por padrão. Uma requisição que já está em execução quando a mudança chega pode terminar com o modelo com que começou.

Uma mudança da conexão de uma fonte espera por cada worker. O novo endereço é lido assim que cada worker parou de responder a partir do antigo, o que leva cerca de um segundo. Um worker que travou não pode avisar: uma mudança feita até 90 segundos depois da falha espera pelo que restar deles, por mais vezes que seja tentada de novo, e uma posterior não espera por nada. Um worker que não consegue alcançar o plano de controle recusa leituras federadas após 80 a 90 segundos, até conseguir, de modo que um failover do plano de controle de cerca de um minuto não recusa nada.

Para garantir que uma mudança vale em toda parte, reinicie. Faça isso sempre depois de restringir uma função ou seus filtros de linha. Retirar uma atribuição, uma associação, uma conta ou um token não exige reinício: vale [em até 5 segundos](security.md#when-a-change-takes-hold).

Defina o intervalo na página Configurações da implantação, em Concorrência, como **Intervalo de recarga das configurações**. O arquivo de configuração o recebe como `server.config_reload_interval`:

```yaml
server:
  config_reload_interval: 2
```

## Autorização {: #authorization }

O que você pode fazer em um ambiente vem apenas das funções atribuídas a você ali. As funções e suas atribuições ficam no esquema próprio de cada ambiente, então atribuir a alguém Developer em `dev` não lhe dá nada em `prod`. Nenhum ambiente acrescenta, remove ou substitui um direito. As funções padrão significam a mesma coisa em todo lugar.

Molde `prod` por atribuição. Um membro que não deve gravar dados nem alterar o modelo em produção tem Analyst ali e Developer nos próprios ambientes. Um pipeline que grava em produção tem Data writer apenas em `prod`. Em `prod`, membros, atribuições de funções e de direitos, conexões, credenciais e metadados de negócio são alterados diretamente por quem tem o direito. A estrutura do modelo e a política de acesso costumam chegar por merge ou deploy, mas quem tem o direito também pode alterá-las em `prod`.

Quatro direitos governam os próprios ambientes.

| Direito | Quem o detém (funções padrão) | O que ele governa |
| --- | --- | --- |
| `environment_switch` | Viewer, e portanto toda função padrão construída sobre ela | Ser servido por um ambiente que não seja `prod` |
| `environment_owned_management` | Developer | Criar um ambiente, e excluir ou mudar o estágio de um que você criou |
| `environment_management` | Org admin | Criar, excluir e proteger qualquer ambiente |
| `environment_data` | Org admin | As escolhas de dados de um ambiente, como o modo de dados e os vínculos de fontes |

Uma alteração em um ambiente consulta as funções atribuídas a você no ambiente que ela altera, seja qual for o ambiente que atende sua requisição. Fazer deploy em `prod`, desfazer uma alteração ali ou aprovar uma mesclagem nele exige `environment_management` em `prod`, mesmo quando você trabalha a partir de `dev`. Uma mesclagem que se aplica na hora precisa desse direito no seu destino, ou de ser dono do destino. Uma mesclagem que aguarda aprovação não precisa de direito nenhum no seu destino. Criar um ambiente, e a integração com o repositório, consultam suas funções em `prod`.

Um token de acesso pessoal atua apenas no ambiente em que foi emitido, independentemente do que você tenha em outros. Fazer deploy em `prod` exige um token emitido em `prod`, assim como criar um ambiente, buscar do remoto e o restante da integração com o repositório. Um token propõe uma mesclagem a partir do próprio ambiente ou para ele, e aplica uma mesclagem apenas no seu próprio. Só um token da origem pode pedir para aposentar essa origem. O token de uma sandbox de demonstração atua em todos os ambientes da sua sandbox.

Um deploy cujo `ref` nomeia o branch de outro ambiente também precisa do direito de navegar nesse branch: `environment_management` ali, ou ser dono desse ambiente.

`prod` não precisa de direito nenhum. Ele atende toda requisição que não nomeia ambiente, e recusá-lo seria recusar toda requisição.

A verificação acontece onde o ambiente é escolhido, antes de chegar a qualquer rota. Como o ambiente é fixado no middleware, uma única verificação cobre HTTP, GraphQL, SQL e os protocolos de rede de uma vez. Um login que não tem função no ambiente que nomeia é recusado ali, então os ambientes em que você pode entrar são aqueles em que você está atribuído.

### Qual ambiente atende uma sessão {: #which-environment-a-session-is-served-by }

Uma requisição HTTP nomeia seu ambiente no cabeçalho `x-provisa-env`. pgwire, Bolt, Flight SQL, gRPC e MCP não carregam esse cabeçalho. Para uma sessão em qualquer um deles, o Provisa escolhe o ambiente exatamente como faz para uma requisição HTTP sem o cabeçalho.

1. O Provisa atende um token de acesso pessoal a partir do ambiente em que o token foi emitido.
2. Sem esse token, o Provisa atende um membro fixado a um ambiente (um visitante de um sandbox) a partir desse ambiente.
3. Todos os demais recebem `prod`.

O Provisa constrói o runtime desse ambiente para a sessão, e cada instrução que a sessão executa lê o modelo desse ambiente. Quando o ambiente não existe mais ou expirou, o Provisa recusa o login. Ele nunca recorre a `prod`.

### Autoridade do dono do ambiente {: #environment-owner-authority }

Dentro de um ambiente que você criou, você tem as capacidades da função Developer, sejam quais forem as funções atribuídas a você ali, menos `usage`. Isso permite construir o modelo no seu próprio branch. Consultar, gravar e obter resultados completos vêm apenas das funções atribuídas a você nesse ambiente.

A concessão é derivada de `environments.created_by` no momento da autorização, nunca escrita em uma
tabela de concessões. Excluir o ambiente a remove no mesmo ato.

Os arquivos do modelo guardam como texto os aliases de steward de cada entidade. Como dono, você pode lê-los
ali, mesmo quando não pode ler a coluna de origem da qual um alias veio. Nos demais lugares nada muda: a página
de uma entidade e as suas consultas mostram os aliases dela apenas se você lê todas as fontes da entidade.

A participação em domínios ainda limita o que o dono pode alterar. Fazer branch muda o que um membro pode fazer;
nunca muda em quais domínios ele pode fazê-lo.

## Ambientes protegidos {: #protected-environments }

Um ambiente pode ser protegido. Um merge ou uma implantação em um ambiente protegido não é aplicado
quando solicitado; ele é proposto, e alguém diferente de quem solicitou precisa aprová-lo.

`prod` fica protegido automaticamente assim que a organização tem mais de um membro. Uma organização de um só membro não consegue cumprir "alguém que não o solicitante", então a regra não vale ali; ela tornaria impossível mesclar em `prod`. Um org_admin pode marcar qualquer ambiente como protegido.

Um pedido de mesclagem é uma linha gravada, e nenhuma caixa de confirmação o substitui. Quem aprova é, por definição, outra pessoa que não o solicitante e não está presente no momento do pedido. Uma confirmação passageira forçaria a aprovação dentro da sessão do solicitante, que é justamente o que a regra proíbe.

A linha da requisição carrega o relatório de merge ao lado da mensagem de quem solicitou. A obsolescência é derivada
no momento da leitura, nunca armazenada, porque replanejar na leitura e comparar com o relatório armazenado é
a única versão que não pode estar errada. Uma requisição obsoleta precisa ser refeita. Quem solicita não pode
aprovar a própria requisição.

Estados do ciclo de vida da requisição: `requested` → `approved`/`rejected` → `applied`. `stale` é derivado.

Deploys a partir de uma ref do repositório passam pela mesma porta, e o pedido fixa o SHA no momento da proposta. Se a ref andar entre a proposta e a decisão, quem aprova lê o relatório do commit fixado, e não o do novo.

!!! note
    A UI de requisições de merge fica na aba **Merge requests** do painel de Ambientes.
    A coluna **Report** mostra o que mudaria em contagem; a linha se expande para mostrar detalhe
    por objeto.

## Os comandos de CLI `env` {: #the-env-cli-commands }

`provisa env deploy` envia o modelo de uma ref para um ambiente. Ele sai com 0 quando o deploy foi aplicado ou era um teste, e com 2 quando o ambiente é protegido e o deploy só foi proposto. Um pipeline que tratasse uma aprovação pendente como um deploy liberado estaria errado, e o código de saída distingue os dois casos.

```
provisa env deploy --org acme --env prod --ref main --token <token> --api <url>
```

`provisa env fetch` traz as branches remotas da organização para o repositório local. Uma implantação pode então
nomear `origin/<branch>`.

```
provisa env fetch --org acme --api <url> --token <token>
```

Ambos os comandos aceitam `--api` (a URL da API do Provisa) e `--token` (um token bearer). Defina
`PROVISA_API_URL` e `PROVISA_API_TOKEN` no ambiente para evitar passá-los em toda chamada.

O pipeline de CI típico para um fluxo apoiado em repositório:

```bash
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
provisa env deploy --org acme --env prod --ref "origin/main" \
  --message "release: $GIT_COMMIT_MSG" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

---

## Veja também {: #see-also }

- [Implantação](deployment.md): como levantar o plano de controle ao qual os ambientes se conectam
- [Commands](commands.md): funções rastreadas e webhooks que aparecem na árvore de cada ambiente
- [Criar ambientes de teste](test-data.md): perfilar a produção, declarar dados falsos, gerar dados sintéticos para um ambiente que não é de produção
- [Métodos de dados falsos](fake-methods.md): cada tipo de dado falso e cada método que uma coluna pode declarar
