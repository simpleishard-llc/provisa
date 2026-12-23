# Segredos {: #secrets }

**Nomes de segredos entram, e valores nunca saem.**

Nenhum endpoint da API devolve o valor de um segredo guardado, e nenhuma UI oferece um botão "mostrar". Quem perdeu um valor o substitui, com a mesma chamada e o mesmo formulário que o criaram. Não é uma decisão de política. O caminho de leitura não existe no código.

---

## Sintaxe de referência {: #reference-syntax }

Três formas de referência são válidas onde quer que o Provisa resolva credenciais:

| Forma | Resolve a partir de | Quem pode usar |
| ------ | -------------- | --------------- |
| `${env:VAR_NAME}` | O ambiente do processo do servidor | Somente configuração de implantação |
| `${secret:NAME}` | O cofre da organização, compartilhado por todos os membros | Qualquer campo que aceite uma referência de credencial |
| `${user:NAME}` | O cofre pessoal de quem está agindo | Qualquer campo que aceite uma referência de credencial |

Num deployment multi-inquilino, mantenha as credenciais da plataforma num serviço de segredos e fora das variáveis de ambiente. Um admin de inquilino pode escrever `${env:...}` num campo de credencial próprio, então qualquer valor do ambiente do processo está ao alcance de todo inquilino. Deixe no ambiente só a credencial do próprio backend de segredos.

A resolução é de falha fechada de ponta a ponta. Um nome de provedor desconhecido, um nome não definido e um backend inacessível levantam erro. Uma referência que não pôde ser resolvida nunca é silenciosamente substituída por uma string vazia.

### Formato do nome {: #name-format }

Nomes de segredos precisam corresponder a `[A-Za-z_][A-Za-z0-9_]*`: letras, dígitos e sublinhados, começando por letra ou sublinhado. O motivo é prático. `${secret:NAME}` é analisado pela gramática de referências, que lê até a `}` de fechamento, então um nome com chave, espaço ou dois-pontos geraria uma referência analisada como outra coisa.

---

## Dois cofres, um serviço {: #two-vaults-one-service }

Toda organização tem dois cofres. Ambos vivem dentro do mesmo serviço de segredos.

**Cofre da organização.** A credencial que um administrador da organização guarda aqui é compartilhada, então todo membro que referencia `${secret:DATABASE_TOKEN}` recebe o mesmo valor. Use-o para credenciais que a *organização* possui, como uma senha de banco de dados compartilhada, uma chave de conta de serviço ou um token de implantação. Ler ou escrever no cofre da organização exige a capacidade `org_settings`.

**Cofre pessoal.** Uma credencial guardada aqui pertence a exatamente uma pessoa. Quando duas pessoas têm cada uma um `GIT_TOKEN`, `${user:GIT_TOKEN}` resolve para o de quem está agindo, então o mesmo texto de referência entrega a cada pessoa a sua própria credencial. Quem não guardou nada recebe um erro, nunca o valor de outra pessoa. Nenhuma capacidade protege o cofre pessoal, porque ter a própria credencial não é um privilégio que um administrador concede, e nenhuma sintaxe de requisição nomeia o cofre de outra pessoa.

O escopo faz parte da própria referência, e nenhuma permissão a envolve. `${secret:NAME}` e `${user:NAME}` nunca respondem um pelo outro.

---

## Escolhendo um serviço de segredos {: #choosing-a-secrets-service }

**Administração → Segurança → Serviço de segredos.** Qualquer pessoa com a capacidade `platform_settings` vê o painel. Ele lista todo backend que a build conhece, com ou sem o SDK instalado, e uma linha acinzentada nomeia o pacote Python que falta em vez de esconder a opção.

Cinco backends acompanham o produto:

| Chave | Rótulo | Requer |
| ----- | ------- | ------- |
| `provisa` | Provisa (built-in, encrypted) | Nada; este é o padrão |
| `hashicorp_vault` | HashiCorp Vault (KV v2) | `hvac` |
| `aws_secrets_manager` | AWS Secrets Manager | `boto3` |
| `gcp_secret_manager` | Google Secret Manager | `google-cloud-secret-manager` |
| `azure_key_vault` | Azure Key Vault (secrets) | `azure-keyvault-secrets` |

A seleção falha de forma fechada. Um backend desconhecido ou indisponível interrompe a inicialização com um erro, e o Provisa nunca recorre a outro em silêncio.

### A credencial do próprio backend {: #the-backends-own-credential }

A credencial de conexão de um backend central é configuração do processo e vem só de `${env:...}`. `${secret:...}` não pode fornecê-la, porque um serviço de segredos cuja própria credencial vive dentro dele nunca poderia ser aberto. A cadeia de confiança termina no ambiente do host por design. O Provisa resolve cada valor de configuração de um backend a partir do ambiente antes de construir o backend.

Por exemplo, uma configuração do Vault em `provisa.yaml`:

```yaml
secrets:
  provider: hashicorp_vault
  hashicorp_vault:
    url: https://vault.internal:8200
    token: ${env:VAULT_TOKEN}   # process env only — never ${secret:...}
    mount: secret
```

### Serviço central vs. built-in {: #central-service-vs-built-in }

Com um serviço central configurado, o Provisa lê dele e nunca escreve nele. Criar e apagar entradas cabe às ferramentas do próprio serviço, então a página de segredos diz isso e não oferece botão de criar.

Com o backend embutido `provisa` ativo, a página de segredos aceita escrita completa. Você cria, substitui e apaga segredos pela UI ou pela API.

---

### Os segredos de uma organização em um serviço central {: #one-organizations-secrets-in-a-central-service }

Uma implantação que hospeda muitas organizações e lê um serviço central o lê, para cada organização, dentro do prefixo próprio dessa organização. Uma referência continua sendo o nome curto (`${secret:db#password}`); o prefixo é adicionado na leitura.

| Serviço | Onde fica o segredo `db` da organização `acme` |
|---|---|
| HashiCorp Vault (KV v2) | `orgs/acme/db` |
| AWS Secrets Manager | `orgs/acme/db` |
| GCP Secret Manager | `org-acme--db` |
| Azure Key Vault | `o4-acme-db` (`o`, o comprimento do id da organização, o id com `_` escrito como `-`, depois o nome) |

Uma referência é recusada, pelo nome, quando:

- seu nome sairia do prefixo: começa com `/`, contém um segmento `..` ou uma barra invertida, ou contém `/` no GCP ou no Azure, cujos nomes são planos;
- seu nome é longo demais para o serviço depois de prefixado (GCP 255 caracteres, Azure 127); isso é recusado quando a referência é salva, com o limite informado;
- nenhuma organização está vinculada à operação que a lê.

Uma implantação de uma única organização lê uma referência exatamente como está escrita, sem prefixo, porque o serviço ao qual está ligada é o daquela organização e nada precisa ser movido.

**Passar para o prefixo.** Em uma implantação de muitas organizações, cada segredo que uma organização referencia precisa estar sob o prefixo dessa organização. Copie cada um para lá com as ferramentas próprias do serviço e depois encurte a referência para o nome dentro do prefixo (`${secret:teams/data/db}`, guardado em `orgs/acme/db`, passa a ser `${secret:db}`). Uma referência cujo segredo não foi movido falha como não encontrada; ela não é lida de onde estava.

## O armazenamento built-in do Provisa {: #provisas-built-in-store }

É o padrão quando nenhum serviço central está configurado. Cada linha de `secrets_store` guarda um blob de envelope cifrado. A coluna `value` é binária, e a chave de decifração fica no ambiente do processo, fora do banco de dados. Uma cópia do model store sem a chave mestra do deployment contém texto cifrado e nada mais.

A criptografia nunca é opcional. Sem uma chave de criptografia configurada para todo o processo, o armazenamento usa um chaveiro local. Se o host não tem chaveiro para guardar uma chave, o armazenamento se recusa a escrever, e o valor nunca é guardado em claro.

**Formato de armazenamento**:

| Coluna | Tipo | Finalidade |
| -------- | ------ | --------- |
| `org_id` | Text | A organização dona deste segredo |
| `owner_id` | Text | `"*"` para o cofre da organização; id de usuário para o cofre pessoal |
| `name` | Text | O nome da referência |
| `value` | LargeBinary | Blob de envelope criptografado |
| `description` | Text | Para que serve o segredo; nunca derivado do valor |
| `updated_by` | Text | Quem o definiu por último |

Uma organização que criou a própria chave de criptografia tem seus segredos envolvidos por essa chave; caso contrário, são envolvidos pela chave da implantação. Veja [Criptografia em repouso](security.md#encryption-at-rest-and-the-organizations-own-keys).

A coluna `value` não é selecionada em nenhuma consulta de listagem.

---

## Endpoints da API {: #api-endpoints }

Todas as rotas ficam sob `/admin/orgs/{org_id}`. O cofre da organização exige `org_settings` nessa organização. O cofre pessoal não exige capacidade, porque o dono é lido da identidade autenticada, e nenhum parâmetro de requisição nomeia o cofre de outra pessoa.

| Método | Caminho | O que faz |
| -------- | ------ | ------------- |
| `GET` | `/admin/orgs/{org_id}/secrets` | Lista nomes e referências do cofre da organização |
| `PUT` | `/admin/orgs/{org_id}/secrets/{name}` | Cria ou substitui um segredo da organização |
| `DELETE` | `/admin/orgs/{org_id}/secrets/{name}` | Exclui um segredo da organização |
| `GET` | `/admin/orgs/{org_id}/my-secrets` | Lista os nomes e referências pessoais de quem chama |
| `PUT` | `/admin/orgs/{org_id}/my-secrets/{name}` | Cria ou substitui um segredo de quem chama |
| `DELETE` | `/admin/orgs/{org_id}/my-secrets/{name}` | Exclui um segredo de quem chama |

Toda resposta devolve metadados e nunca o valor: o nome, a descrição, `updated_at`, `updated_by` e a string `reference` para colar. O corpo do `PUT` leva `value` (obrigatório) e `description` (opcional). Substituir é a mesma chamada que criar, porque o nome é a identidade e não há um ID separado.

Toda escrita fica registrada no log de auditoria. A entrada nomeia quem agiu e o segredo. Nem o valor nem seu comprimento são registrados.

---

## Onde `${secret:NAME}` é resolvido {: #where-secretname-resolves }

A resolução acontece dentro de uma operação vinculada. Nada é resolvido na importação nem na inicialização. O armazenamento lê e decifra os segredos da organização uma vez, quando a operação começa, e guarda o mapa enquanto ela dura. Fora de uma operação vinculada, `${secret:NAME}` gera um erro.

Dois pontos de chamada estabelecem o vínculo:

**Operações remotas do Git.** A URL remota do repositório de uma organização pode conter uma referência `${secret:...}` ou `${user:...}`, como um token de push embutido na URL. O roteador de ambientes vincula então o cofre da organização e o cofre pessoal do usuário que age em torno da chamada ao git. Com a forma `${user:GIT_TOKEN}`, um commit fica sob a credencial de quem fez o push. Nenhuma conta de serviço compartilhada participa.

**Leitura de chaves de API de fornecedores de IA.** Quando o Provisa lê a chave do fornecedor de LLM de uma organização e essa chave está guardada como referência `${secret:NAME}`, ele vincula o cofre da organização para essa requisição. A referência é resolvida na saída, e o texto da referência nunca chega ao fornecedor.

---

## Chaves de fornecedor de IA da organização como referências de segredo {: #org-ai-vendor-keys-as-secret-references }

A chave de fornecedor de IA de uma organização (Anthropic, OpenAI e outros) pode ser guardada como referência `${secret:NAME}` em vez de uma chave literal.

Guarde a chave no cofre da organização primeiro:

```
PUT /admin/orgs/{org_id}/secrets/OPENAI_KEY
{ "value": "sk-...", "description": "OpenAI production key" }
```

Depois configure a IA da organização para referenciá-la:

```
vendor key field → ${secret:OPENAI_KEY}
```

A referência é guardada cifrada em `org_secrets`. No momento da consulta, o Provisa resolve `${secret:OPENAI_KEY}` contra o cofre da organização e entrega a chave literal ao SDK do fornecedor. Rotacionar a entrada do cofre vale na hora, sem mudar a configuração da organização.

---

## De onde vem uma chave de IA {: #where-an-ai-key-comes-from }

A chave que uma chamada de IA usa depende de quantas organizações o seu servidor mantém.

### Em um servidor de várias organizações {: #on-a-server-of-many-organizations }

Com `multitenancy: true`, a IA de uma organização roda apenas com as chaves que essa organização guardou em **Admin → AI Models**. Isso vale para a chave de cada fornecedor de modelo e para a chave do Jev. Vale para todo uso, da lista do seletor de modelos à descoberta de relacionamentos, ao assistente de chat, à busca de tabelas e às ferramentas MCP. O Provisa nunca lê uma chave de IA do ambiente do servidor para uma organização deste servidor.

Uma organização sem chave guardada para um fornecedor não recebe IA desse fornecedor. A página AI Models mostra o fornecedor como sem chave. Uma chamada é recusada com HTTP 409 antes de qualquer coisa ser enviada:

```json
{
  "detail": "anthropic has no API key. Add one under Admin, AI Models.",
  "code": "ai.key_required",
  "params": {"vendor": "anthropic"}
}
```

A busca de tabelas devolve a mesma recusa.

Endereços e servidores de modelos locais seguem a mesma regra. Cada recusa abaixo é um 409 que nomeia o endpoint ou o modelo e diz onde corrigir.

| O que a organização configurou | Resposta | Correção |
|---|---|---|
| Um endpoint de IA cuja chave é um nome de variável simples ou `${env:NAME}` | `ai.endpoint_key_from_server` | Dê ao endpoint uma chave `${secret:NAME}` do cofre da sua organização |
| Um endpoint de IA cujo endereço é `${env:NAME}` | `ai.endpoint_address_from_server` | Escreva o endereço do próprio endpoint |
| Um modelo de embeddings cuja chave é um nome de variável simples ou `${env:NAME}` | `ai.vector_model_key_from_server` | Dê ao modelo uma chave `${secret:NAME}` |
| Um modelo de embeddings cujo endereço é `${env:NAME}` | `ai.vector_model_address_from_server` | Escreva o `base_url` do próprio modelo |
| Um modelo de embeddings Ollama sem `base_url` | `ai.vector_model_local_server` | Dê ao modelo o endereço do seu próprio Ollama |
| Ollama ou LM Studio como fornecedor | `ai.local_server_from_environment` | Declare um endpoint de IA no endereço do seu próprio servidor de modelos |
| Um fornecedor acessado com as credenciais de nuvem do próprio servidor, como Vertex AI ou Bedrock | `ai.vendor_uses_server_credentials` | Escolha um fornecedor que aceite uma chave, ou um endpoint de IA |

O endpoint da camada de sandbox é a única exceção. O operador o atribui, e a sua chave é um segredo no cofre da organização do deployment, nomeado pela configuração `sandbox.ai_api_key`; veja [IA no sandbox](hosted-sandbox.md#ai-in-the-sandbox). Qualquer outro endpoint cuja chave seja uma variável de ambiente é recusado com `ai.endpoint_key_from_server`. Isso inclui um endpoint declarado na configuração do deployment.

Dois SDKs de fornecedores leem configurações do ambiente quando elas não lhes são dadas: o da Anthropic e o da OpenAI. O Provisa constrói todo cliente desses SDKs com cada valor informado. Isso cobre Anthropic, OpenAI e os fornecedores compatíveis com OpenAI DeepSeek, Nebius, SambaNova e Inception. Cada cliente recebe a chave, o endereço do próprio fornecedor e, para um cliente OpenAI, nenhum cabeçalho de organização ou projeto. Os SDKs deles não leem nada disso do ambiente do servidor. Um modelo local do Hugging Face é baixado sem o `HF_TOKEN` do servidor.

**Para o operador.** Deixe `ANTHROPIC_CUSTOM_HEADERS` e `OPENAI_CUSTOM_HEADERS` sem definir em um servidor de várias organizações. O SDK do fornecedor envia esses cabeçalhos seja o que for que receba, então, enquanto qualquer um deles estiver definido, toda chamada por esse SDK é recusada com `ai.server_environment_sets`.

### Em uma instalação de uma organização {: #on-an-install-of-one-organization }

O padrão é `multitenancy: false`. Uma chave que a organização guardou ainda vem primeiro. Quando ela não guardou nenhuma, o Provisa lê a variável de ambiente do deployment para esse fornecedor:

| Fornecedor | Variável |
|---|---|
| Anthropic | `ANTHROPIC_API_KEY` |
| OpenAI | `OPENAI_API_KEY` |
| Cohere | `CO_API_KEY` |
| Groq | `GROQ_API_KEY` |
| Mistral | `MISTRAL_API_KEY` |
| xAI | `XAI_API_KEY` |
| DeepSeek | `DEEPSEEK_API_KEY` |
| Together | `TOGETHER_API_KEY` |
| Fireworks | `FIREWORKS_API_KEY` |
| Nebius | `NEBIUS_API_KEY` |
| SambaNova | `SAMBANOVA_API_KEY` |
| Inception | `INCEPTION_API_KEY` |
| Jev | `TYPESAFEAI_API_KEY` |

Coloque a variável no `.env` do deployment, e toda chamada Anthropic a usa até que um admin guarde uma chave:

```bash
ANTHROPIC_API_KEY=sk-ant-...
```

Sem uma chave guardada e sem a variável, a chamada recebe a mesma recusa `ai.key_required`.

Ollama e LM Studio não usam chave. O Provisa os alcança no endereço de `OLLAMA_API_URL` ou `LMSTUDIO_API_URL`, ou no localhost do próprio servidor.

O `api_key_env` de um endpoint de IA é lido como está escrito. Um nome simples ou `${env:NAME}` vem do ambiente do servidor; `${secret:NAME}` vem do cofre da sua organização.

Nos dois modos, um endpoint ou modelo de embeddings cuja chave não resolve para nada é recusado com um `409`: `ai.endpoint_key_unset` para um endpoint, `ai.vector_model_key_unset` para um modelo de embeddings. A mensagem nomeia o campo que não está definido.

---

## As credenciais dos stores da própria implantação {: #the-deployments-own-store-credentials }

As senhas dos stores que o Provisa executa (PostgreSQL, Redis, MinIO, a conta de administrador do Grafana e o segredo compartilhado do cluster Trino) não são segredos em nenhum dos dois cofres. Elas são geradas por implantação e mantidas pela implantação: em `~/.provisa/store-credentials.env` (modo 600), no estado do Terraform, ou no Secret do Kubernetes que `credentials.existingSecret` do chart Helm nomeia. Veja [Fortalecimento da implantação](security.md#deployment-hardening).

---

## Acesso do administrador da plataforma {: #platform-admin-access }

Um admin de plataforma que opera o plano de controle não consegue ler os valores secretos de nenhuma organização. A guarda `org_settings` recusa de saída `cross_org` e o bypass de plataforma, porque administrar o ciclo de vida de uma organização não dá leitura das credenciais que ela guarda. O servidor impõe isso por conta própria, seja o que for que a UI mostre.

---

## Veja também {: #see-also }

- [Modelo de segurança](security.md): controle de acesso em camadas, autenticação e log de auditoria
- [Referência de configuração](configuration.md): sintaxe `${env:VAR}` para credenciais em nível de processo
