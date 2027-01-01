# Como escalar o Provisa {: #how-to-scale-provisa }

A configuração do Provisa é uma única declaração do patrimônio de dados da empresa, e todas as instâncias do Provisa se coordenam a partir dela. Cada processo lê o mesmo modelo do mesmo plano de controle.

Para mudar o modelo em produção, [implante a mudança e reinicie](environments.md#changing-a-production-model) todos os nós, inclusive os coordenadores. Uma mudança feita com os nós em execução [chega a cada um deles dentro do intervalo de propagação](environments.md#changing-the-model-of-a-running-server).

---

## Modos de processo {: #process-modes }

Cada processo do Provisa inicia em um de três modos, definido no lançamento e fixo durante toda a vida do processo.

### `every` (o padrão) {: #every-the-default }

Um processo no modo `every` atende requisições de dados, executa o trabalho em segundo plano e serve a interface de administração. Uma implantação de nó único executa um processo `every`.

```bash
provisa run
# same as:
provisa run --mode every
```

### `query` {: #query }

Um processo `query` atende requisições de dados e serve a interface de administração. Ele não executa trabalho em segundo plano.

```bash
provisa run --mode query
```

### `coordinator` {: #coordinator }

Um processo `coordinator` executa o trabalho em segundo plano e serve a interface de administração. As requisições de dados que chegam em `/data` ou por Arrow Flight são recusadas com HTTP 503 antes de alcançar uma rota; a recusa nomeia o transporte e orienta quem chamou a usar um nó `query` ou `every`.

```bash
provisa run --mode coordinator
```

---

## Topologia escalada {: #scaled-topology }

Comece com um processo `every`. Quando a carga de consultas crescer, separe os papéis.

```
  clients ───► load balancer ─────► query node
                               ├──► query node
                               └──► query node (or direct)

  background work ────────────────► coordinator node
```

**Nó coordenador.** O coordenador executa a interface de administração, o agendador e todo o trabalho em segundo plano. Escale-o primeiro verticalmente. Com mais CPU e memória, ele suporta mais jobs em segundo plano simultâneos antes que valha a pena adicionar um segundo nó.

O trabalho em segundo plano é reivindicado job a job. As construções de réplicas usam advisory locks de sessão no plano de controle, limitados a uma construção por réplica por região, com limites de slots por motor e por host. As atualizações de exibições obtêm um lease por exibição por meio de um UPDATE condicional atômico. Como nenhum dos dois mecanismos precisa de um líder global, mais nós coordenadores reivindicam jobs diferentes em paralelo sem configuração extra. Quando a carga em segundo plano passar do que um coordenador suporta, adicione outros.

**Nós de consulta.** Os nós de consulta são limitados pela CPU. Cada nó aplica a governança a uma requisição e a roteia, compila e codifica as linhas do resultado em lotes à medida que o motor as transmite. Em conjuntos de resultados grandes, a codificação desloca o custo para a rede. A memória por requisição permanece limitada porque os resultados são sempre transmitidos em fluxo. Escale os nós de consulta por quantidade.

**Redis.** Todos os nós de uma região compartilham um Redis. Cada lista GraphQL enviada por HTTP passa por ele a caminho do cliente, e as respostas em cache ficam nele até o fim do seu TTL. Dimensione a memória dele para as maiores respostas que você quer guardar em cache e para as que são enviadas ao mesmo tempo. Escale-o verticalmente, passando para um nó maior. O cálculo está em [Dimensionar o Redis para respostas GraphQL grandes](configuration.md#size-redis-for-large-graphql-answers).

---

## Um processo worker ocupado {: #a-busy-worker-process }

Um nó pode executar vários processos worker nas mesmas portas. Um supervisor pergunta a cada um, cerca de duas vezes por segundo, se ele responde. Ele encerra e substitui um worker que não responde a tempo, e todas as conexões que esse worker mantinha são perdidas.

As inicializações do próprio Provisa esperam 120 segundos: o contêiner de `docker-compose.app.yml` e `start-ui-install.sh` com `PROVISA_WORKERS` definido. O padrão do uvicorn, 5 segundos, é curto demais, porque um worker não consegue responder enquanto uma única etapa longa retém o interpretador Python. Com uma projeção de grafo de 3.000.000 de relacionamentos na memória, uma coleta de lixo levou 5,2 segundos.

Se você mesmo inicia o uvicorn com `--workers`, dê a ele o mesmo limite:

```bash
uvicorn main:app --workers 8 --timeout-worker-healthcheck 120
```

Um worker travado ainda é substituído, após 120 segundos. Até lá, seus clientes esperam e o supervisor não verifica nenhum outro worker.

---

## Conexões com uma fonte {: #connections-to-a-source }

Cada processo worker mantém seu próprio pool de conexões para cada fonte. Um pool abre no máximo `pool_max` conexões, 10 por padrão. Quando todas estão ocupadas, a próxima requisição espera por uma.

Assim, uma fonte pode receber até processos worker × `pool_max` conexões, contadas em todos os nós que atendem requisições de dados. O PostgreSQL aceita 100 por padrão e reserva 3 delas para superusuários. No tamanho de pool padrão, nove processos worker (90 conexões) cabem nesse limite e dez não.

Essa conta cobre uma única fonte. Duas fontes no mesmo servidor de banco de dados têm cada uma seus próprios pools, e as conexões do próprio motor de federação e as de todos os outros clientes do servidor contam para o mesmo limite.

Com mais workers do que isso, faça uma destas coisas:

- **Reduza `pool_max` na fonte.** Divida as conexões que você pode dar ao Provisa pelo número de processos worker. Com 16 workers e 80 conexões disponíveis, defina `pool_max: 5`. Mais workers com pools menores podem manter o banco de dados tão ocupado quanto menos workers com pools maiores.
- **Aumente `max_connections` no servidor PostgreSQL.** Isso exige reiniciar o servidor, e cada conexão usa memória nele.
- **Coloque o PgBouncer na frente da fonte.** Defina `use_pgbouncer: true` e `pgbouncer_port`. Os pools do Provisa passam então a se conectar ao PgBouncer, que divide entre eles um número menor de conexões com o servidor.

```yaml
sources:
  - id: sales-pg
    type: postgresql
    host: postgres
    port: 5432
    pool_max: 5   # 16 workers x 5 = 80 connections
```

O tamanho que você define em uma fonte permanece como você o definiu.

---

## Endereçamento dos clientes {: #client-addressing }

A configuração mais simples coloca os nós de consulta atrás de um balanceador de carga em um único endereço. Todos os clientes o usam.

Um nó ou pool com endereço próprio funciona ao lado do pool compartilhado. Dê a ele um nome DNS e aponte clientes específicos diretamente para lá. Também é possível ter vários pools, cada um com seu endereço. Adicionar pools dá mais capacidade e mais flexibilidade de endereçamento. A separação de cargas de trabalho cabe às regiões, descritas a seguir.

O coordenador responde por HTTP em seu próprio endereço. Aponte para lá o tráfego da interface de administração para mantê-lo fora do pool de consultas.

---

## Separação de cargas de trabalho: regiões {: #workload-separation-regions }

Uma região é uma instância do Provisa com um motor dedicado e endereço próprio, que compartilha o mesmo modelo e plano de controle de todas as outras regiões.

Declare uma região `provisioning` para isolar as construções de réplicas e as atualizações de exibições. Dê a ela um motor grande e um endereço próprio. O trabalho de provisionamento roda como trabalho em segundo plano dos coordenadores naquela região; os outros nós da região reivindicam construções e atualizações de forma independente.

```yaml
platform:
  regions:
    - id: main
      address: provisa.example.com
    - id: provisioning
      address: provisioning.provisa.example.com
```

```bash
# main region: query nodes for user-facing requests
provisa run --mode query --region main

# provisioning region: coordinator nodes for replica builds and view refreshes
provisa run --mode coordinator --region provisioning
```

A configuração da organização seleciona suas regiões e atribui a cada uma uma configuração de armazenamentos: motor, armazenamento de réplicas, cache, armazenamento de estado e registro de requisições. Uma tabela pode ser fixada em uma região; uma tabela que não está fixada em nenhuma pode ser replicada em todas.

Do lado do usuário, `provisioning.provisa.example.com` é apenas um endereço. A implantação dá a ele o nome que combinar com a linguagem da equipe; poderia ser `refresh.internal` ou `etl.provisa.example.com`.

Para o isolamento dentro do motor quando o Trino é o motor, valem os grupos de recursos do Trino por organização. Veja a configuração em [Implantação](deployment.md#kubernetes-helm).

---

## Resumo do dimensionamento {: #sizing-summary }

| Tipo de nó | Escalar por | Dimensionar por |
|---|---|---|
| Nó de consulta | Quantidade | CPU (rede para resultados grandes) |
| Motor de federação | — | Memória |
| Banco de dados de origem | `pool_max` por fonte | Processos worker × `pool_max`, abaixo do limite de conexões do servidor |
| Redis | Um nó maior | Memória (respostas GraphQL em cache mais as que estão sendo enviadas) |
| Nó coordenador | Quantidade (jobs reivindicados um a um) | Volume de jobs em segundo plano |
