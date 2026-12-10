# 版本发布 {: #releasing }

发布通过推送（push）git 标签触发。标签名称决定发布渠道。关于一项变更如何进入发布，以及目前使用哪些阶段，参见[发布流程](release-process.md)。

## 标签命名约定 {: #tag-conventions }

| 标签格式 | 渠道 | GitHub Release 类型 |
| ----------- | --------- | ------------------- |
| `v1.2.3-alpha.1` | alpha | Pre-release |
| `v1.2.3-beta.1` | beta | Pre-release |
| `v1.2.3-rc.1` | rc | Pre-release |
| `v1.2.3` | stable | Latest release |

## 创建发布 {: #creating-a-release }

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

CI 工作流（`build-dmg.yml`，名为"Build Provisa Packages"）会在任何 `v*` 标签上触发，并执行以下工作，其中大部分并行运行：

1. **Resolve release metadata** — 从标签后缀检测渠道，推导 PEP 440 版本和资产名称
2. **Download / package Trino plugins** — 拉取 Calcite Trino 连接器并打包为 tarball
3. **Pull core / obs / demo Docker images** — 保存服务镜像的 tarball（arm64，另加 amd64 core 供 Windows 容器层使用）
4. **Build macOS Core / Obs / Demo DMGs** — 在 `macos-15`（Apple Silicon）上运行，离线环境（airgapped）
5. **Build Linux AppImage** — core，离线环境
6. **Build Windows Core installer** — 原生、内嵌 Python、无需 Docker
7. **Build Windows Container-tier installer** — WSL2 + Trino，按需获取镜像（无需 VirtualBox/OVA）
8. **Build JDBC driver** — Maven shaded JAR
9. **Build and test Python client**，然后 **Publish to PyPI**
10. **Publish GitHub Release** — 检查草稿发布是否带有全部资产，然后取消草稿状态，并为 beta/rc 设置 pre-release 标志

## 资产如何到达发布版本 {: #how-assets-reach-the-release }

每个构建发布资产的任务在构建完成后，会立即用 `attach-release-assets` 操作（`.github/actions/attach-release-assets`）自行把资产附加到草稿发布上。当该标签的草稿尚不存在时，该操作会创建它（通过从不取消草稿状态的 `ensure-release`），并运行 `gh release upload <tag> <files> --clobber`。每个文件只上传一次。GitHub 不支持从工作流工件到发布资产的服务端复制，而先前的设计会在发布任务中下载每个工件并再次上传，在 v0.1.0-alpha.510 上耗时超过 30 分钟。

附加步骤只在真正的发布上运行：它的 `if: inputs.publish` 仅当运行是在其所指名的标签上、并勾选了 `publish` 启动时才为 true。试运行不附加任何内容，而是把每个资产作为工作流工件上传到该次运行，文件缺失时该上传会失败，因此一次全绿的试运行就表明每个资产都已构建。在真正的发布上，只有当同一次运行的另一个任务读取某个工作流工件时，任务才会保留它：PyPI 任务读取客户端和 notebook 的 wheel，安装程序读取 UI 构建、镜像 tarball 和 Trino 插件。

发布任务（“Release: attach and publish”，`release-publish.yml`）不下载任何内容，也不附加任何内容。它读取草稿的资产列表，并在缺少任何预期的安装程序、镜像 tarball、JAR 或 wheel（每个平台一个 `provisa` wheel，加上客户端和 notebook）时拒绝取消草稿状态。然后它取消发布的草稿状态。JDBC JAR 的 Sigstore 证明由构建该 JAR 的任务生成。

要发布一个其发布任务未运行的版本，请手动触发“Release: attach and publish”，填入该发布的 `version` 并勾选 `publish`。资产已经在草稿上，因此该触发会验证它们、取消发布的草稿状态，并推送引擎和 Flight 代理镜像。

## 发布资产 {: #release-assets }

每次发布都会发布以下资产，全部附加到 GitHub Release（wheel 也会同步发布到 PyPI）：

| 资产 | 平台／用途 |
| ------- | ---------------- |
| `Provisa-<tag>-macOS.dmg` | macOS Core（Apple Silicon，离线环境） |
| `Provisa-Runtime-<tag>-macOS.dmg` | macOS 原生 Python 运行时（与 Core 一起挂载） |
| `Provisa-Obs-<tag>-macOS.dmg` | macOS 可观测性扩展 |
| `Provisa-Demo-<tag>-macOS.dmg` | macOS 演示扩展（需要 Obs） |
| `Provisa-<tag>-linux-x86_64.AppImage` | Linux x86_64 core（离线环境） |
| `Provisa-<tag>-windows-x64.exe` | Windows x64 原生安装程序（内嵌 Python，无需 Docker） |
| `Provisa-Container-<tag>-windows-x64.exe` | Windows x64 容器层升级（WSL2 + Trino） |
| `provisa-jdbc-<tag>.jar` | JDBC 驱动程序 — Tableau、PowerBI、DBeaver |
| `provisa_client-<pep440>-py3-none-any.whl` | Python 客户端（同时发布于 PyPI） |
| `provisa-core-images-<arch>-<tag>.sha256` | Core Services 镜像清单（arm64、amd64）：每个镜像资产及其 sha256 |
| `provisa-core-image-<name>-<arch>-<tag>.tar.gz` | 单个 Core Services 镜像（arm64、amd64；离线环境）；1 GiB 及以上的镜像以 `.part1`、`.part2`、... 发布 |
| `provisa-obs-images-<tag>.tar.gz` | Observability Stack 镜像（可选） |
| `provisa-demo-images-<tag>.tar.gz` | Demo Data Pack 镜像（可选） |
| `provisa-trino-plugins-<tag>.tar.gz` | Coordination Engine 连接器（SharePoint、Splunk、File） |

Python 客户端版本会自动转换为 PEP 440 格式：
`v0.1.0-alpha.1` → `0.1.0a1`，`v0.1.0-beta.1` → `0.1.0b1`，`v0.1.0-rc.1` → `0.1.0rc1`。

## PyPI 发布设置（一次性） {: #pypi-publishing-setup-one-time }

一个发布版本的每个 Python 包都通过可信发布（trusted publishing）上传到 PyPI：由任务的 GitHub OIDC 令牌（`id-token: write`）完成身份验证，不读取任何 API 令牌。每个项目都在 pypi.org 上把负责上传它的工作流列为可信发布者（**Your projects → Manage → Publishing**）：

| 项目 | 工作流 | 任务 | 环境 |
| ------- | -------- | --- | ----------- |
| `provisa-client`、`provisa-notebook`、`provisa-sdk`、`provisa-duckdb-ext` | `build-dmg.yml` | `publish-pypi` | 任意 |
| `provisa-pyspark` | `build-dmg.yml` | `publish-pypi` | `pypi` |
| `provisa-python-runtime` | `build-dmg.yml` | `publish-python-runtime-pypi` | `pypi-python-runtime` |
| `provisa-spacy-en-core-web-sm` | `build-dmg.yml` | `publish-spacy-model-pypi` | `pypi-spacy-model` |
| `provisa` | `build-dmg.yml` | `publish-provisa-pypi`，在 `publish-pypi` 之后（它固定 `provisa-notebook`） | 任意 |
| `provisa-pg-ext` | `build-pg-extensions.yml` | `publish-pypi` | 任意 |

`publish-pypi` 和 `publish-provisa-pypi` 任务在 GitHub 环境 `pypi` 中运行，`publish-python-runtime-pypi` 在 `pypi-python-runtime` 中运行，`publish-spacy-model-pypi` 在 `pypi-spacy-model` 中运行：PyPI 对每个仓库、工作流和环境只允许一个待定发布者，来自该环境的令牌可满足以环境 `pypi` 或任意环境注册的待定发布者。尚未在 PyPI 上的项目，使用具有相同工作流的待定发布者。上传只在发布时运行（在其标签上启动并勾选了 `publish` 的运行），且在每个分支都构建完成之后；只有上传成功后，发布才会取消草稿状态。PyPI 拒绝发给可复用工作流的可信发布者令牌，因此每次上传都是顶层工作流的任务，而绝不是某个 `release-*.yml` 分支的任务。

## 签名与供应链 {: #signing-and-supply-chain }

发布工作流构建时，每个发布工件所带有的内容：

| 工件 | 签名 |
| -------- | --------- |
| PyPI 上的 `provisa`、`provisa-client`、`provisa-notebook`、`provisa-sdk`、`provisa-pyspark` | 每个文件一份经 Sigstore 签名的 PEP 740 证明（`attestations: true`），可在 pypi.org 上验证 |
| PyPI 上的 `provisa-pg-ext`、`provisa-duckdb-ext` | 每个文件一份经 Sigstore 签名的 PEP 740 证明 |
| JDBC 驱动 `.jar` | Sigstore 构建来源证明（`actions/attest-build-provenance`） |
| macOS `.dmg` 安装程序 | Developer ID 代码签名和 Apple 公证 |
| Windows `.exe` 安装程序 | 未签名 |
| Linux `.AppImage` | 未签名 |

用 `pip install provisa` 安装服务器；在 Linux 上，为获得纯 CPU 版 torch，请加上 `--extra-index-url https://download.pytorch.org/whl/cpu`。每个 wheel 也会附加到 GitHub 发布版本上，供安装程序使用。配置了代码签名证书时，Windows 构建会使用 Authenticode 签名（`WINDOWS_CERT_PFX_BASE64`、`WINDOWS_CERT_PFX_PASSWORD`、`WINDOWS_CERT_TIMESTAMP_URL`，由 `packaging/windows/build-sfx.ps1` 读取）；目前未配置，因此以未签名形式发布。

依赖项和 CVE 关卡：

- Python 依赖项在 `uv.lock` 中带哈希锁定；CI 使用 `uv sync --frozen` 安装它们。
- `CVE Audit` 工作流（`.github/workflows/cve-audit.yml`）在每次推送到 `main`、每个拉取请求以及每周，对锁定的集合运行 `pip-audit`。
- 发布时，`provisa` 和 `provisa-client` 的构建各自生成一份 CycloneDX SBOM，并对所发布的内容运行 `pip-audit`。JDBC 驱动使用 `grype --fail-on medium` 扫描。任何发现都会使任务失败，且发布不会发布任何内容：PyPI 上传和 GitHub 发布都会等待这些任务。SBOM 和 CVE 报告会附加到每个发布上。
- 桌面安装程序在发布运行器上从源代码构建 `provisa` wheel，并在构建时用 `pip` 解析其依赖项，而不是从 `uv.lock` 解析；发布 CVE 关卡扫描的是锁定的集合，而不是安装程序捆绑的依赖项。
- `packaging/pypi/requirements-embedded.lock` 是 `provisa[embedded]` 的哈希固定解析结果，供离线（airgap）镜像使用（参见 `packaging/pypi/MIRROR-CHECKLIST.md`）。它是手动重新生成的，而不是每次发布都生成。

## 所需的仓库密钥 {: #required-repository-secrets }

请在 **Settings → Secrets → Actions** 中配置以下内容：

| 密钥 | 所需用途 | 说明 |
| -------- | ------------- | ------------- |
| `APPLE_CERT_P12_BASE64` | 签名构建 | Base64 编码的 `.p12` 证书文件（见下文） |
| `APPLE_CERT_P12_PASSWORD` | 签名构建 | 从 Keychain Access 导出 `.p12` 时设置的密码 |
| `APPLE_DEVELOPER_ID` | 签名构建 | 完整证书名称：`Developer ID Application: Your Name (TEAMID)` |
| `APPLE_NOTARYTOOL_APPLE_ID` | 公证构建 | Apple ID 电子邮件地址 |
| `APPLE_NOTARYTOOL_PASSWORD` | 公证构建 | 来自 appleid.apple.com 的应用程序专用密码（不是你的登录密码） |
| `APPLE_NOTARYTOOL_TEAM_ID` | 公证构建 | 10 个字符的 Apple Team ID |

没有这些密钥的构建仍能成功完成，但会生成未签名／未公证的 DMG（用户将看到 Gatekeeper 警告）。

## 导出 .p12 证书 {: #exporting-the-p12-certificate }

1. 打开 **Keychain Access** → 登录钥匙串 → **My Certificates**
2. 查找 **Developer ID Application: Your Name (TEAMID)**，展开以确认私钥嵌套在其下方
3. 同时选中证书及其私钥 → 右键点击 → **Export 2 Items** → 另存为 `.p12` → 设置一个强密码
4. 进行 Base64 编码并复制到剪贴板：

   ```bash
   base64 -i YourCert.p12 | pbcopy
   ```

5. 将其粘贴为 `APPLE_CERT_P12_BASE64` 的值；将 `APPLE_CERT_P12_PASSWORD` 设置为步骤 3 中的密码

## 查找你的证书名称 {: #finding-your-certificate-name }

```bash
security find-identity -v -p codesigning | grep "Developer ID Application"
```

复制引号中的完整字符串。这个字符串就是 `APPLE_DEVELOPER_ID` 的值。

## 删除错误的标签 {: #deleting-a-bad-tag }

```bash
git tag -d v1.2.3-alpha.1
git push origin :refs/tags/v1.2.3-alpha.1
```

然后在界面中删除对应的 GitHub Release，再重新打标签。
