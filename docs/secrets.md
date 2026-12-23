# Secrets

**Secret names go in, and values never come back out.**

No API endpoint returns a stored secret value, and no UI offers a "show" button. Someone who has lost a value replaces it, with the same call and the same form that created it. This isn't a policy choice. The read path doesn't exist in the code.

---

## Reference syntax

Three reference forms are valid wherever Provisa resolves credentials:

| Form | Resolves from | Who can use it |
| ------ | -------------- | --------------- |
| `${env:VAR_NAME}` | The server process's environment | Deployment configuration only |
| `${secret:NAME}` | The org vault, shared by all members | Any field that accepts a credential reference |
| `${user:NAME}` | The acting person's personal vault | Any field that accepts a credential reference |

On a multi-tenant deployment, keep platform credentials in a secrets service and out of environment variables. A tenant admin can write `${env:...}` into a credential field of their own, so any value in the process environment is within every tenant's reach. Leave only the secrets backend's own credential in the environment.

Resolution is fail-closed throughout. An unknown provider name, an unset name, and an unreachable backend all raise an error. A reference that could not be resolved is never silently replaced with an empty string.

### Name format

Secret names must match `[A-Za-z_][A-Za-z0-9_]*`: letters, digits and underscores, starting with a letter or underscore. The reason is practical. `${secret:NAME}` is parsed by the reference grammar, which reads up to the closing `}`, so a name with a brace, space or colon would produce a reference that parses as something else.

---

## Two vaults, one service

Every org has two vaults. Both live inside the same secrets service.

**Org vault.** A credential an org admin stores here is shared, so every member who references `${secret:DATABASE_TOKEN}` gets the same value. Use it for credentials the *organization* owns, such as a shared database password, a service account key or a deployment token. Reading or writing the org vault requires the `org_settings` capability.

**Personal vault.** A credential stored here belongs to exactly one person. When two people each hold a `GIT_TOKEN`, `${user:GIT_TOKEN}` resolves to whichever of them is acting, so the same reference text hands each person their own credential. Someone who has stored nothing gets an error and never someone else's value. No capability gates the personal vault, because holding your own credential isn't a privilege an administrator grants, and no request syntax names another person's vault.

The scope is part of the reference itself, and no permission wraps around it. `${secret:NAME}` and `${user:NAME}` never answer for each other.

---

## Choosing a secrets service

**Admin → Security → Secrets service.** Anyone holding the `platform_settings` capability sees the panel. It lists every backend the build knows, whether or not its SDK is installed, and a greyed-out row names the Python package that's missing instead of hiding the option.

Five backends ship:

| Key | Label | Needs |
| ----- | ------- | ------- |
| `provisa` | Provisa (built-in, encrypted) | Nothing; this is the default |
| `hashicorp_vault` | HashiCorp Vault (KV v2) | `hvac` |
| `aws_secrets_manager` | AWS Secrets Manager | `boto3` |
| `gcp_secret_manager` | Google Secret Manager | `google-cloud-secret-manager` |
| `azure_key_vault` | Azure Key Vault (secrets) | `azure-keyvault-secrets` |

Selection fails closed. An unknown or unavailable backend stops startup with an error, and Provisa never falls back to another one quietly.

### The backend's own credential

A central backend's connection credential is process configuration, and it comes from `${env:...}` alone. `${secret:...}` can't supply it, because a secrets service whose own credential lives inside itself could never be opened. The chain of trust ends in the host environment by design. Provisa resolves every config value of a backend from the environment before it builds the backend.

For example, a Vault configuration in `provisa.yaml`:

```yaml
secrets:
  provider: hashicorp_vault
  hashicorp_vault:
    url: https://vault.internal:8200
    token: ${env:VAULT_TOKEN}   # process env only — never ${secret:...}
    mount: secret
```

### Central service vs. built-in

With a central service configured, Provisa reads from it and never writes to it. Creating and deleting entries belongs to the service's own tooling, so the Secrets page says so and offers no create button.

With the built-in `provisa` backend active, the Secrets page is fully writable. You create, replace and delete secrets from the UI or through the API.

---

### One organization's secrets in a central service

A deployment that holds many organizations and reads a central service reads it for each organization inside that organization's own prefix. A reference stays the short name (`${secret:db#password}`); the prefix is added when it is read.

| Service | Where organization `acme`'s secret `db` is kept |
|---|---|
| HashiCorp Vault (KV v2) | `orgs/acme/db` |
| AWS Secrets Manager | `orgs/acme/db` |
| GCP Secret Manager | `org-acme--db` |
| Azure Key Vault | `o4-acme-db` (`o`, the length of the organization id, the id with `_` written as `-`, then the name) |

A reference is refused, by name, when:

- its name would leave the prefix: it starts with `/`, holds a `..` segment or a backslash, or holds `/` in GCP or Azure, whose names are flat;
- its name is too long for the service once prefixed (GCP 255 characters, Azure 127); this is refused when the reference is saved, with the limit stated;
- no organization is bound to the operation that reads it.

A deployment of one organization reads a reference exactly as written, with no prefix, because the service it is wired to is that organization's own and nothing has to be moved.

**Moving to the prefix.** On a deployment of many organizations, every secret an organization references has to sit under that organization's prefix. Copy each one there with the service's own tooling, then shorten the reference to the name inside the prefix (`${secret:teams/data/db}` kept at `orgs/acme/db` becomes `${secret:db}`). A reference whose secret has not been moved fails as not found; it is not read from where it was.

## Provisa's built-in store

This is the default when no central service is configured. Every row in `secrets_store` holds an encrypted envelope blob. The `value` column is binary, and the decryption key lives in the process environment, outside the database. A copy of the model store without the deployment's master key holds ciphertext and nothing else.

Encryption is never optional. When no process-wide encryption key is configured, the store uses a local keychain. If the host has no keychain to hold a key, the store refuses to write, and the value is never stored in the clear.

**Storage shape**:

| Column | Type | Purpose |
| -------- | ------ | --------- |
| `org_id` | Text | The org that owns this secret |
| `owner_id` | Text | `"*"` for org vault; user id for personal vault |
| `name` | Text | The reference name |
| `value` | LargeBinary | Encrypted envelope blob |
| `description` | Text | What the secret is for; never derived from the value |
| `updated_by` | Text | Who last set it |

An organization that has created its own encryption key has its secrets wrapped under that key; otherwise they are wrapped under the deployment's. See [Encryption at Rest](security.md#encryption-at-rest-and-the-organizations-own-keys).

The `value` column is not selected in any listing query.

---

## API endpoints

All routes sit under `/admin/orgs/{org_id}`. The org vault requires `org_settings` in that org. The personal vault requires no capability, because the owner is read off the authenticated identity, and no request parameter names someone else's vault.

| Method | Path | What it does |
| -------- | ------ | ------------- |
| `GET` | `/admin/orgs/{org_id}/secrets` | List org vault names and references |
| `PUT` | `/admin/orgs/{org_id}/secrets/{name}` | Create or replace one org secret |
| `DELETE` | `/admin/orgs/{org_id}/secrets/{name}` | Delete one org secret |
| `GET` | `/admin/orgs/{org_id}/my-secrets` | List the caller's personal names and references |
| `PUT` | `/admin/orgs/{org_id}/my-secrets/{name}` | Create or replace one of the caller's secrets |
| `DELETE` | `/admin/orgs/{org_id}/my-secrets/{name}` | Delete one of the caller's secrets |

Every response returns metadata and never the value: the name, description, `updated_at`, `updated_by`, and the `reference` string to paste. The `PUT` body carries `value` (required) and `description` (optional). A replace is the same call as a create, because the name is the identity and there is no separate ID.

Every write is recorded in the audit log. The entry names the actor and the secret. Neither the value nor its length is recorded.

---

## Where `${secret:NAME}` resolves

Resolution happens inside a bound operation. Nothing resolves at import time or at startup. The store reads and decrypts the org's secrets once, when the operation starts, and holds the map for as long as it runs. Outside a bound operation, `${secret:NAME}` raises an error.

Two call sites establish the binding:

**Git remote operations.** An org's repository remote URL can contain a `${secret:...}` or `${user:...}` reference, such as a push token embedded in the URL. The environments router then binds both the org vault and the acting user's personal vault around the git call. With the `${user:GIT_TOKEN}` form, a commit lands under the credential of whoever pushed it. No shared service account is involved.

**AI vendor API key reads.** When Provisa reads an org's LLM vendor key and that key is stored as a `${secret:NAME}` reference, it binds the org vault for that request. The reference is resolved on the way out, and the reference text itself never reaches the vendor.

---

## Org AI vendor keys as secret references

An org's AI vendor key (Anthropic, OpenAI, and others) can be stored as a `${secret:NAME}` reference instead of a literal key.

Store the key in the org vault first:

```
PUT /admin/orgs/{org_id}/secrets/OPENAI_KEY
{ "value": "sk-...", "description": "OpenAI production key" }
```

Then set the org's AI configuration to reference it:

```
vendor key field → ${secret:OPENAI_KEY}
```

The reference is stored encrypted in `org_secrets`. At query time Provisa resolves `${secret:OPENAI_KEY}` against the org vault and hands the literal key to the vendor SDK. Rotating the vault entry takes effect immediately, with no configuration change on the org settings side.

---

## Where an AI key comes from

The key an AI call uses depends on how many organizations your server holds.

### On a server of many organizations

With `multitenancy: true`, an organization's AI runs only on the keys that organization stored under **Admin → AI Models**. That holds for every model vendor's key and for the Jev key. It holds for every use, from the model picker's list to relationship discovery, the chat assistant, table search and the MCP tools. Provisa never reads an AI key from the server's environment for an organization on this server.

An organization with no stored key for a vendor gets no AI from that vendor. The AI Models page shows the vendor as having no key. A call is refused with HTTP 409 before anything is sent:

```json
{
  "detail": "anthropic has no API key. Add one under Admin, AI Models.",
  "code": "ai.key_required",
  "params": {"vendor": "anthropic"}
}
```

Table search returns the same refusal.

Addresses and local model servers follow the same rule. Each refusal below is a 409 that names the endpoint or model and says where to fix it.

| What the organization configured | Answer | Fix |
|---|---|---|
| An AI endpoint whose key is a bare variable name or `${env:NAME}` | `ai.endpoint_key_from_server` | Give the endpoint a `${secret:NAME}` key from your organization's vault |
| An AI endpoint whose address is `${env:NAME}` | `ai.endpoint_address_from_server` | Write the endpoint's own address |
| An embedding model whose key is a bare variable name or `${env:NAME}` | `ai.vector_model_key_from_server` | Give the model a `${secret:NAME}` key |
| An embedding model whose address is `${env:NAME}` | `ai.vector_model_address_from_server` | Write the model's own `base_url` |
| An Ollama embedding model with no `base_url` | `ai.vector_model_local_server` | Give the model the address of your own Ollama |
| Ollama or LM Studio as the vendor | `ai.local_server_from_environment` | Declare an AI endpoint at your own model server's address |
| A vendor reached with the server's own cloud credentials, such as Vertex AI or Bedrock | `ai.vendor_uses_server_credentials` | Choose a vendor that takes a key, or an AI endpoint |

The sandbox tier's endpoint is the one exception. The operator assigns it, and its key is a secret in the deployment organization's vault, named by the `sandbox.ai_api_key` setting; see [AI in the sandbox](hosted-sandbox.md#ai-in-the-sandbox). Any other endpoint whose key is an environment variable is refused with `ai.endpoint_key_from_server`. That includes an endpoint declared in the deployment's configuration.

Two vendor SDKs read settings from the environment when they are not given them: Anthropic's and OpenAI's. Provisa builds every client on those SDKs with each value given. That covers Anthropic, OpenAI, and the OpenAI-compatible vendors DeepSeek, Nebius, SambaNova and Inception. Each client gets the key, the vendor's own address and, for an OpenAI client, no organization or project header. Their SDKs read none of these from the server's environment. A local Hugging Face model is downloaded without the server's `HF_TOKEN`.

**For the operator.** Leave `ANTHROPIC_CUSTOM_HEADERS` and `OPENAI_CUSTOM_HEADERS` unset on a server of many organizations. The vendor's SDK sends those headers whatever it is given, so while either is set every call through that SDK is refused with `ai.server_environment_sets`.

### On an install of one organization

The default is `multitenancy: false`. A key the organization stored still comes first. When it stored none, Provisa reads the deployment's environment variable for that vendor:

| Vendor | Variable |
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

Put the variable in the deployment's `.env`, and every Anthropic call uses it until an admin stores a key:

```bash
ANTHROPIC_API_KEY=sk-ant-...
```

With neither a stored key nor the variable, the call gets the same `ai.key_required` refusal.

Ollama and LM Studio take no key. Provisa reaches them at the address in `OLLAMA_API_URL` or `LMSTUDIO_API_URL`, or on the server's own localhost.

An AI endpoint's `api_key_env` is read as written. A bare name or `${env:NAME}` comes from the server's environment; `${secret:NAME}` comes from your organization's vault.

In either mode, an endpoint or embedding model whose key resolves to nothing is refused with a `409`: `ai.endpoint_key_unset` for an endpoint, `ai.vector_model_key_unset` for an embedding model. The message names the field that is not set.

---

## The deployment's own store credentials

The passwords of the stores Provisa runs (PostgreSQL, Redis, MinIO, Grafana's admin account and the Trino cluster's shared secret) are not secrets in either vault. They are generated per deployment and kept by the deployment: in `~/.provisa/store-credentials.env` (mode 600), in the Terraform state, or in the Kubernetes Secret the Helm chart's `credentials.existingSecret` names. See [Deployment Hardening](security.md#deployment-hardening).

---

## Platform admin access

A platform admin operating the control plane can't read any org's secret values. The `org_settings` guard refuses `cross_org` and the platform bypass outright, because administering an org's lifecycle gives no read of the credentials that org keeps. The server enforces this on its own, whatever the UI shows.

---

## See also

- [Security Model](security.md): layered access control, authentication, and audit logging
- [Configuration Reference](configuration.md): `${env:VAR}` syntax for process-level credentials
