# SQL

O Provisa lê o SQL do PostgreSQL, sobre os nomes do seu modelo. Esta página trata das ferramentas para escrevê-lo no navegador e das duas cláusulas que o Provisa acrescenta ao PostgreSQL. A mesma instrução dá a mesma resposta seja qual for o motor que a execute, e os mesmos direitos se aplicam como quer que ela seja escrita.

## Escrever SQL no navegador {: #writing-sql-in-the-browser }

A página SQL tem um editor e um **Canvas**. O Canvas desenha a mesma instrução como tabelas e joins, então uma mudança em um aparece no outro. Arraste tabelas da barra lateral para ele para começar uma consulta.

### Descobrir como as tabelas se conectam {: #find-how-tables-connect }

Você não precisa conhecer os joins de antemão. Clique com Shift em duas ou mais tabelas no Canvas e escolha **How do these connect?** O Provisa lista as formas mais curtas de ir de uma à outra por relacionamentos aprovados, e descreve cada uma em uma frase:

> Cada linha de orders corresponde a uma linha de customers.

Aponte para uma rota para pré-visualizá-la. **Add these tables** a coloca na consulta, junto com as tabelas por onde ela passa. Uma tabela que não se liga a mais nada é marcada como **Not connected**, e você pode fazer a mesma pergunta só sobre ela.

Os joins que o Canvas acrescenta mantêm as linhas sem correspondência. Ative **Keep only matches** para descartá-las, ou defina o tipo de um único join clicando nele.

### Perguntar ao Polly onde você está trabalhando {: #ask-polly-where-you-are-working }

Selecione parte de uma instrução e pressione Ctrl+' (⌘' em um Mac). Uma pequena caixa se abre sob a seleção, onde o Polly pode explicar o SQL, corrigi-lo, otimizá-lo ou fazer o que você digitar. A mesma caixa se abre a partir de uma mensagem de erro e do cabeçalho de uma coluna de resultados.

A sua instrução fica como está até você escolher **Replace selection** ou **Insert below**. Se você editou o texto nesse meio-tempo, nada é escrito e a caixa diz por quê. **Continue in Polly** leva a conversa para o painel do Polly.

Enquanto você digita, os editores SQL sugerem os seus domínios, as tabelas e colunas deles, e as palavras-chave, funções e tipos que você pode usar aqui. Instruções que o Provisa não executa, como `COPY`, `GRANT` e `VACUUM`, não são sugeridas. A exceção é um comando que envia SQL nativo a uma fonte: o editor dele sugere as palavras do próprio PostgreSQL.

## PIVOT e UNPIVOT {: #pivot-and-unpivot }

O PostgreSQL não tem nenhuma das duas cláusulas. O Provisa acrescenta ambas, na forma que o T-SQL do SQL Server usa, com aspas duplas em volta dos nomes onde o T-SQL tem colchetes. Elas funcionam no explorador de SQL, sobre pgwire e Flight SQL, e na definição de uma view.

Cada uma se apoia em um item de `FROM`: uma tabela, uma view ou uma subconsulta.

### PIVOT: linhas em colunas {: #pivot-rows-into-columns }

```sql
FROM source PIVOT (aggregate(value) FOR column IN ("email", "phone")) AS name
```

Tome uma tabela com uma linha para cada valor que um cliente tem:

| hub_key | key_space | value |
| --- | --- | --- |
| 1 | email | `a@example.com` |
| 1 | phone | 555-0100 |
| 2 | email | `b@example.com` |

Isto dá uma linha para cada `hub_key`, com uma coluna para cada nome listado:

```sql
SELECT *
FROM (SELECT hub_key, key_space, value FROM entities.customer__values) AS v
PIVOT (MAX(value) FOR key_space IN ("email", "phone")) AS g
```

| hub_key | email | phone |
| --- | --- | --- |
| 1 | `a@example.com` | 555-0100 |
| 2 | `b@example.com` | null |

- **Pelo que ele agrupa.** Por toda coluna da origem que a cláusula não nomeia. Selecione só as que você quer em uma subconsulta, como acima.
- **Os nomes listados.** Cada um é o valor a procurar e o nome da coluna criada. Ele é convertido para o tipo da coluna com que é comparado, então `FOR year IN ("2024", "2025")` funciona em um inteiro. Para dar outro nome a uma coluna, faça isso na lista do `SELECT`.
- **Os valores precisam ser listados.** `FOR key_space IN (ANY)` e uma subconsulta são recusados, porque as colunas de uma resposta são conhecidas antes de ela rodar.
- **Uma só agregação**, e o nome depois de `AS` é obrigatório.

### UNPIVOT: colunas em linhas {: #unpivot-columns-into-rows }

```sql
FROM source UNPIVOT (value FOR column IN ("email", "phone")) AS name
```

Isto dá uma linha para cada coluna listada de cada linha. `value` e `column` são os nomes das duas colunas criadas:

```sql
SELECT id, kind, value
FROM crm.people
UNPIVOT (value FOR kind IN ("email", "phone")) AS u
```

Uma coluna que é null não dá linha. As colunas listadas precisam ter um tipo comum. Onde não têm, converta-as para um só tipo em uma subconsulta.

### O que cada uma representa {: #what-each-stands-for }

As duas são formas mais curtas de escrever SQL que você poderia escrever à mão. O Provisa as substitui por ele antes que qualquer outra coisa leia a instrução, e nenhum motor recebe qualquer uma das duas cláusulas. O primeiro exemplo significa:

```sql
SELECT hub_key,
       MAX(CASE WHEN key_space = 'email' THEN value END) AS email,
       MAX(CASE WHEN key_space = 'phone' THEN value END) AS phone
FROM entities.customer__values
GROUP BY hub_key
```

Os direitos se aplicam, portanto, como a essa instrução. Regras de linha e máscaras se aplicam primeiro à origem, e onde `value` está mascarado para o seu papel, `email` e `phone` contêm valores mascarados. Um PIVOT agrupa só por colunas que o seu papel pode ver, e nomear uma que ele não pode ver é recusado.

Uma view salva com qualquer uma das cláusulas é armazenada como o SQL que ela representa, e a sua definição aparece assim quando você a abre de novo. Um PIVOT direto em uma tabela agrupa pelas colunas que a tabela tem quando a view é salva. Para agrupar por uma acrescentada depois, salve a view de novo.

Uma cláusula que o Provisa não consegue substituir é recusada com o motivo, e nunca é deixada de fora da instrução. Três motivos comuns:

| A mensagem diz | Faça isto |
| --- | --- |
| The columns of the source are not known here | Nomeie-as em uma subconsulta: `FROM (SELECT a, b FROM ...) AS source PIVOT (...)` |
| Its result would have two columns of one name | Deixe a outra coluna fora da subconsulta, ou dê a ela outro nome ali |
| It stands on a join | Coloque o join em uma subconsulta que nomeie as suas colunas |

## Asteriscos que o PostgreSQL não tem {: #stars-postgresql-doesnt-have }

Alguns motores aceitam um asterisco que representa colunas escolhidas por um padrão, ou um asterisco em lugares onde o PostgreSQL não tem nenhum. O Provisa os recusa em todos os motores, em uma consulta e quando você salva uma view:

- `COLUMNS(...)`
- um asterisco com um padrão, como em `* LIKE 'a%'`, ou com `ILIKE`, `SIMILAR TO` ou `GLOB`
- `ORDER BY *`, `(*)`, `ROW(*)` e `* AS name`

A mensagem nomeia a forma e pede que você nomeie as colunas. Os asteriscos do próprio PostgreSQL funcionam como sempre, entre eles `t.*`, `count(*)` e `ROW(t.*)`.
