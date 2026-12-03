# Lançamento (Releasing) {: #releasing }

Releases são disparados ao enviar uma tag git. O nome da tag determina o canal. Para saber como uma mudança chega a uma versão, e quais estágios estão em uso hoje, veja [Processo de release](release-process.md).

## Convenções de Tag {: #tag-conventions }

| Formato de tag | Canal | Tipo de GitHub Release |
| ----------- | --------- | ------------------- |
| `v1.2.3-alpha.1` | alpha | Pre-release |
| `v1.2.3-beta.1` | beta | Pre-release |
| `v1.2.3-rc.1` | rc | Pre-release |
| `v1.2.3` | stable | Latest release |

## Criando um Release {: #creating-a-release }

```bash
# Alpha
git tag v1.2.3-alpha.1 && git push origin v1.2.3-alpha.1

# Beta
git tag v1.2.3-beta.1 && git push origin v1.2.3-beta.1

# Release candidate
git tag v1.2.3-rc.1 && git push origin v1.2.3-rc.1

# Stable
git tag v1.2.3 && git push origin v1.2.3
```

O workflow de CI (`build-dmg.yml`, chamado "Build Provisa Packages") dispara em qualquer tag `v*` e roda estes jobs, a maioria em paralelo:

1. **Resolver metadados de release.** Detecta o canal a partir do sufixo da tag, deriva a versão PEP 440 e os nomes de asset.
2. **Baixar / empacotar plugins Trino.** Puxa conectores Calcite Trino e empacota um tarball.
3. **Puxar imagens Docker core / obs / demo.** Salva tarballs de imagem de serviço (arm64, mais amd64 core para o nível de container Windows)
4. **Build de DMGs Core / Obs / Demo macOS.** Roda em `macos-15` (Apple Silicon), air-gapped.
5. **Build do AppImage Linux.** Core, air-gapped.
6. **Build do instalador Core Windows.** Nativo, Python embutido, sem Docker.
7. **Build do instalador de nível Container Windows.** WSL2 + Trino, busca imagens sob demanda (sem VirtualBox/OVA)
8. **Build do driver JDBC.** JAR shaded do Maven.
9. **Build e teste do cliente Python**, depois **Publicação no PyPI**
10. **Publicar GitHub Release.** Verifica que o release em rascunho tem todos os assets, depois tira o rascunho e define a flag de pre-release para beta/rc.

## Como os Assets Chegam ao Release {: #how-assets-reach-the-release }

Cada job que constrói um asset de release o anexa ele mesmo ao release em rascunho, logo depois de construí-lo, com a action `attach-release-assets` (`.github/actions/attach-release-assets`). A action cria o rascunho da tag quando ele ainda não existe (por meio de `ensure-release`, que nunca tira o rascunho) e executa `gh release upload <tag> <files> --clobber`. Cada arquivo é enviado uma vez. O GitHub não tem cópia no servidor de um artefato de workflow para um asset de release, e o desenho anterior, que baixava todo artefato no job de publicação e o enviava de novo, levou mais de 30 minutos na v0.1.0-alpha.510.

A etapa de anexar roda apenas em um release de verdade: o seu `if: inputs.publish` só é verdadeiro quando a execução foi iniciada na tag que ela nomeia com `publish` marcado. Uma execução de teste não anexa nada. Ela envia cada asset à execução como artefato de workflow, e esse envio falha quando o arquivo está ausente, então uma execução de teste verde mostra que todo asset foi construído. Em um release, um job só mantém um artefato de workflow quando outro job da mesma execução o lê: os jobs do PyPI leem os wheels do cliente e do notebook, e os instaladores leem o build da UI, os tarballs de imagem e os plugins Trino.

O job de publicação ("Release: attach and publish", `release-publish.yml`) não baixa nada e não anexa nada. Ele lê a lista de assets do rascunho e se recusa a tirar o rascunho se faltar qualquer instalador, tarball de imagem, JAR ou wheel esperado (um wheel `provisa` por plataforma, o do cliente e o do notebook). Depois tira o rascunho do release. A atestação Sigstore do JAR do JDBC é feita no job que constrói o JAR.

Para publicar um release cujo job de publicação não rodou, dispare "Release: attach and publish" à mão com a `version` do release e `publish` marcado. Os assets já estão no rascunho, então o disparo os verifica, tira o rascunho do release e envia as imagens do motor e do proxy Flight.

## Assets do Release {: #release-assets }

Cada release publica os seguintes assets, todos anexados ao GitHub Release (o wheel também vai ao PyPI):

| Asset | Plataforma / Uso |
| ------- | ---------------- |
| `Provisa-<tag>-macOS.dmg` | macOS Core (Apple Silicon, air-gapped) |
| `Provisa-Runtime-<tag>-macOS.dmg` | Runtime Python nativo macOS (montar junto do Core) |
| `Provisa-Obs-<tag>-macOS.dmg` | Extensão de Observabilidade macOS |
| `Provisa-Demo-<tag>-macOS.dmg` | Extensão de Demonstração macOS (exige Obs) |
| `Provisa-<tag>-linux-x86_64.AppImage` | Core Linux x86_64 (air-gapped) |
| `Provisa-<tag>-windows-x64.exe` | Instalador nativo Windows x64 (Python embutido, sem Docker) |
| `Provisa-Container-<tag>-windows-x64.exe` | Upgrade de nível container Windows x64 (WSL2 + Trino) |
| `provisa-jdbc-<tag>.jar` | Driver JDBC para Tableau, PowerBI e DBeaver |
| `provisa_client-<pep440>-py3-none-any.whl` | Cliente Python (também PyPI) |
| `provisa-core-images-<arch>-<tag>.sha256` | Manifesto das imagens dos Serviços Core (arm64, amd64): cada asset de imagem com seu sha256 |
| `provisa-core-image-<name>-<arch>-<tag>.tar.gz` | Uma imagem dos Serviços Core (arm64, amd64; air-gap); uma imagem de 1 GiB ou mais é publicada como `.part1`, `.part2`, ... |
| `provisa-obs-images-<tag>.tar.gz` | Imagens da Stack de Observabilidade (opcional) |
| `provisa-demo-images-<tag>.tar.gz` | Imagens do Pacote de Dados de Demonstração (opcional) |
| `provisa-trino-plugins-<tag>.tar.gz` | Conectores do Motor de Coordenação (SharePoint, Splunk, File) |

A versão do cliente Python é automaticamente convertida para o formato PEP 440:
`v0.1.0-alpha.1` → `0.1.0a1`, `v0.1.0-beta.1` → `0.1.0b1`, `v0.1.0-rc.1` → `0.1.0rc1`.

## Configuração de Publicação PyPI (única vez) {: #pypi-publishing-setup-one-time }

Todo pacote Python de uma versão vai para o PyPI com o trusted publishing: o token OIDC do GitHub do job (`id-token: write`) o autentica, e nenhum token de API é lido. Cada projeto nomeia no pypi.org o workflow que o envia como trusted publisher (**Your projects → Manage → Publishing**):

| Projeto | Workflow | Job | Ambiente |
| ------- | -------- | --- | ----------- |
| `provisa-client`, `provisa-notebook`, `provisa-sdk`, `provisa-duckdb-ext` | `build-dmg.yml` | `publish-pypi` | qualquer |
| `provisa-pyspark` | `build-dmg.yml` | `publish-pypi` | `pypi` |
| `provisa-python-runtime` | `build-dmg.yml` | `publish-python-runtime-pypi` | `pypi-python-runtime` |
| `provisa-spacy-en-core-web-sm` | `build-dmg.yml` | `publish-spacy-model-pypi` | `pypi-spacy-model` |
| `provisa` | `build-dmg.yml` | `publish-provisa-pypi`, depois de `publish-pypi` (ele fixa `provisa-notebook`) | qualquer |
| `provisa-pg-ext` | `build-pg-extensions.yml` | `publish-pypi` | qualquer |

Os jobs `publish-pypi` e `publish-provisa-pypi` rodam no ambiente do GitHub `pypi`, `publish-python-runtime-pypi` em `pypi-python-runtime` e `publish-spacy-model-pypi` em `pypi-spacy-model`: o PyPI permite um publisher pendente por repositório, workflow e ambiente, e um token desse ambiente satisfaz os publishers pendentes registrados com o ambiente `pypi` ou com qualquer ambiente. Um projeto que ainda não está no PyPI recebe um publisher pendente com o mesmo workflow. Os uploads rodam apenas em uma versão (uma execução iniciada na sua tag com `publish` marcado), depois que cada etapa for construída, e a versão deixa de ser rascunho somente depois que eles tiverem sucesso. O PyPI recusa um token de trusted publisher emitido para um workflow reutilizável, então todo upload é um job do workflow de nível superior, nunca de uma etapa `release-*.yml`.

## Assinatura e Cadeia de Suprimentos {: #signing-and-supply-chain }

O que cada artefato de release carrega, conforme os workflows de release o constroem:

| Artefato | Assinatura |
| -------- | --------- |
| `provisa`, `provisa-client`, `provisa-notebook`, `provisa-sdk`, `provisa-pyspark` no PyPI | Atestação PEP 740 assinada com Sigstore por arquivo (`attestations: true`), verificável em pypi.org |
| `provisa-pg-ext`, `provisa-duckdb-ext` no PyPI | Atestação PEP 740 assinada com Sigstore por arquivo |
| `.jar` do driver JDBC | Atestação de build provenance do Sigstore (`actions/attest-build-provenance`) |
| Instaladores macOS `.dmg` | Assinatura de código Developer ID e notarização da Apple |
| Instaladores Windows `.exe` | Não assinados |
| Linux `.AppImage` | Não assinado |

Instale o servidor com `pip install provisa`; no Linux, adicione `--extra-index-url https://download.pytorch.org/whl/cpu` para o torch somente de CPU. Cada wheel também é anexado à versão do GitHub para os instaladores. O build do Windows assina com Authenticode quando um certificado de assinatura de código está configurado (`WINDOWS_CERT_PFX_BASE64`, `WINDOWS_CERT_PFX_PASSWORD`, `WINDOWS_CERT_TIMESTAMP_URL`, lidos por `packaging/windows/build-sfx.ps1`); nenhum está configurado, então ele é distribuído sem assinatura.

Dependências e gates de CVE:

- As dependências Python são travadas com hashes em `uv.lock`; a CI as instala com `uv sync --frozen`.
- O workflow `CVE Audit` (`.github/workflows/cve-audit.yml`) executa `pip-audit` sobre o conjunto travado a cada push em `main`, a cada pull request e semanalmente.
- No release, os builds de `provisa` e `provisa-client` produzem cada um um SBOM CycloneDX e executam `pip-audit` sobre o que é distribuído. O driver JDBC é verificado com `grype --fail-on medium`. Um achado faz o job falhar, e o release não publica nada, porque tanto os uploads para o PyPI quanto o release do GitHub aguardam esses jobs. Os SBOMs e os relatórios de CVE são anexados a cada release.
- Os instaladores desktop constroem o wheel `provisa` a partir do código-fonte no runner de release e resolvem suas dependências com `pip` no momento do build, não a partir de `uv.lock`; o gate de CVE do release verifica o conjunto travado, não as dependências embutidas nos instaladores.
- `packaging/pypi/requirements-embedded.lock` é uma resolução de `provisa[embedded]` com hashes fixados para mirrors airgap (veja `packaging/pypi/MIRROR-CHECKLIST.md`). Ele é regenerado manualmente, não a cada release.

## Segredos de Repositório Necessários {: #required-repository-secrets }

Configure estes em **Settings → Secrets → Actions**:

| Segredo | Necessário para | Descrição |
| -------- | ------------- | ------------- |
| `APPLE_CERT_P12_BASE64` | Builds assinados | Arquivo de certificado `.p12` codificado em Base64 (veja abaixo) |
| `APPLE_CERT_P12_PASSWORD` | Builds assinados | Senha definida ao exportar o `.p12` do Keychain Access |
| `APPLE_DEVELOPER_ID` | Builds assinados | Nome completo do certificado: `Developer ID Application: Your Name (TEAMID)` |
| `APPLE_NOTARYTOOL_APPLE_ID` | Builds notarizados | E-mail do Apple ID |
| `APPLE_NOTARYTOOL_PASSWORD` | Builds notarizados | Senha específica do app de appleid.apple.com (não sua senha de login) |
| `APPLE_NOTARYTOOL_TEAM_ID` | Builds notarizados | ID de Team Apple de 10 caracteres |

Builds sem esses segredos são bem-sucedidos mas produzem um DMG não assinado/não notarizado (usuários verão um aviso do Gatekeeper).

## Exportando o Certificado .p12 {: #exporting-the-p12-certificate }

1. Abra **Keychain Access** → login keychain → **My Certificates**
2. Encontre **Developer ID Application: Your Name (TEAMID)** e expanda para confirmar que a chave privada está aninhada abaixo
3. Selecione tanto o certificado quanto sua chave privada → clique com o botão direito → **Export 2 Items** → salve como `.p12` → defina uma senha forte
4. Codifique em Base64 e copie para a área de transferência:

   ```bash
   base64 -i YourCert.p12 | pbcopy
   ```

5. Cole como o valor de `APPLE_CERT_P12_BASE64`; defina `APPLE_CERT_P12_PASSWORD` para a senha do passo 3

## Encontrando o Nome do Seu Certificado {: #finding-your-certificate-name }

```bash
security find-identity -v -p codesigning | grep "Developer ID Application"
```

Copie a string completa entre aspas. Essa string é o valor de `APPLE_DEVELOPER_ID`.

## Excluindo uma Tag Ruim {: #deleting-a-bad-tag }

```bash
git tag -d v1.2.3-alpha.1
git push origin :refs/tags/v1.2.3-alpha.1
```

Depois exclua o GitHub Release correspondente na UI antes de recriar a tag.
