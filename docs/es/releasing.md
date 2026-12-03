# Publicación de versiones {: #releasing }

Las versiones se activan al enviar (push) una etiqueta de git. El nombre de la etiqueta determina el canal. Para saber cómo llega un cambio a una versión y qué etapas se usan hoy, consulte [Proceso de versiones](release-process.md).

## Convenciones de etiquetas {: #tag-conventions }

| Formato de etiqueta | Canal | Tipo de GitHub Release |
| ----------- | --------- | ------------------- |
| `v1.2.3-alpha.1` | alpha | Pre-release |
| `v1.2.3-beta.1` | beta | Pre-release |
| `v1.2.3-rc.1` | rc | Pre-release |
| `v1.2.3` | stable | Latest release |

## Crear una versión {: #creating-a-release }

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

El flujo de trabajo de CI (`build-dmg.yml`, llamado "Build Provisa Packages") se activa con cualquier etiqueta `v*` y ejecuta estos jobs, la mayoría en paralelo:

1. **Resolve release metadata.** Detecta el canal a partir del sufijo de la etiqueta, deriva la versión PEP 440 y los nombres de los assets.
2. **Download / package Trino plugins.** Descarga los conectores Calcite Trino y empaqueta un tarball.
3. **Pull core / obs / demo Docker images.** Guarda los tarballs de las imágenes de servicio (arm64, más amd64 core para el nivel de contenedor de Windows)
4. **Build macOS Core / Obs / Demo DMGs.** Se ejecuta en `macos-15` (Apple Silicon), sin conexión (airgapped).
5. **Build Linux AppImage.** Core, sin conexión (airgapped).
6. **Build Windows Core installer.** Nativo, Python embebido, sin Docker.
7. **Build Windows Container-tier installer.** WSL2 + Trino, obtiene las imágenes bajo demanda (sin VirtualBox/OVA)
8. **Build JDBC driver.** JAR shaded de Maven.
9. **Build and test Python client**, y luego **Publish to PyPI**
10. **Publish GitHub Release.** Comprueba que el release en borrador lleve todos los assets, luego deja de ser borrador y activa la marca de pre-release para beta/rc.

## Cómo llegan los assets a la versión {: #how-assets-reach-the-release }

Cada job que compila un asset de la versión lo adjunta él mismo al release en borrador, justo después de compilarlo, con la acción `attach-release-assets` (`.github/actions/attach-release-assets`). La acción crea el borrador de la etiqueta cuando aún no existe (mediante `ensure-release`, que nunca deja de ser borrador) y ejecuta `gh release upload <tag> <files> --clobber`. Cada archivo se sube una sola vez. GitHub no tiene copia del lado del servidor de un artefacto de workflow a un asset de release, y el diseño anterior, que descargaba cada artefacto en el job de publicación y lo volvía a subir, tardó más de 30 minutos en v0.1.0-alpha.510.

El paso de adjuntar se ejecuta solo en una versión real: su `if: inputs.publish` es verdadero solo cuando la ejecución se inició en la etiqueta que nombra con `publish` marcado. Una ejecución de prueba no adjunta nada. En su lugar sube cada asset a la ejecución como artefacto de workflow, y esa subida falla cuando falta el archivo, así que una ejecución de prueba en verde demuestra que se compiló cada asset. En una versión, un job conserva un artefacto de workflow solo cuando otro job de la misma ejecución lo lee: los jobs de PyPI leen los wheels del cliente y del notebook, y los instaladores leen la compilación de la UI, los tarballs de imágenes y los plugins de Trino.

El job de publicación ("Release: attach and publish", `release-publish.yml`) no descarga ni adjunta nada. Lee la lista de assets del borrador y se niega a dejar de ser borrador si falta algún instalador, tarball de imagen, JAR o wheel esperado (un wheel de `provisa` por plataforma, el cliente y el notebook). Después el release deja de ser borrador. La atestación Sigstore del JAR de JDBC se hace en el job que compila el JAR.

Para publicar una versión cuyo job de publicación no se ejecutó, lance a mano "Release: attach and publish" con la `version` de la versión y `publish` marcado. Los assets ya están en el borrador, así que el lanzamiento los verifica, deja de ser borrador el release y sube las imágenes del motor y del proxy Flight.

## Recursos de la versión {: #release-assets }

Cada versión publica los siguientes assets, todos adjuntos al GitHub Release (el wheel también se publica en PyPI):

| Asset | Plataforma / Uso |
| ------- | ---------------- |
| `Provisa-<tag>-macOS.dmg` | macOS Core (Apple Silicon, sin conexión) |
| `Provisa-Runtime-<tag>-macOS.dmg` | Runtime nativo de Python para macOS (montar junto con Core) |
| `Provisa-Obs-<tag>-macOS.dmg` | Extensión de observabilidad para macOS |
| `Provisa-Demo-<tag>-macOS.dmg` | Extensión de demostración para macOS (requiere Obs) |
| `Provisa-<tag>-linux-x86_64.AppImage` | Core para Linux x86_64 (sin conexión) |
| `Provisa-<tag>-windows-x64.exe` | Instalador nativo para Windows x64 (Python embebido, sin Docker) |
| `Provisa-Container-<tag>-windows-x64.exe` | Actualización al nivel de contenedor para Windows x64 (WSL2 + Trino) |
| `provisa-jdbc-<tag>.jar` | Driver JDBC para Tableau, PowerBI y DBeaver |
| `provisa_client-<pep440>-py3-none-any.whl` | Cliente de Python (también en PyPI) |
| `provisa-core-images-<arch>-<tag>.sha256` | Manifiesto de imágenes de Core Services (arm64, amd64): cada asset de imagen con su sha256 |
| `provisa-core-image-<name>-<arch>-<tag>.tar.gz` | Una imagen de Core Services (arm64, amd64; sin conexión); una imagen de 1 GiB o más se publica como `.part1`, `.part2`, ... |
| `provisa-obs-images-<tag>.tar.gz` | Imágenes del Observability Stack (opcional) |
| `provisa-demo-images-<tag>.tar.gz` | Imágenes del Demo Data Pack (opcional) |
| `provisa-trino-plugins-<tag>.tar.gz` | Conectores del Coordination Engine (SharePoint, Splunk, File) |

La versión del cliente de Python se convierte automáticamente al formato PEP 440:
`v0.1.0-alpha.1` → `0.1.0a1`, `v0.1.0-beta.1` → `0.1.0b1`, `v0.1.0-rc.1` → `0.1.0rc1`.

## Configuración de publicación en PyPI (una sola vez) {: #pypi-publishing-setup-one-time }

Todos los paquetes de Python de una versión van a PyPI con la publicación de confianza (trusted publishing): el token OIDC de GitHub del job (`id-token: write`) lo autentica, y no se lee ningún token de API. Cada proyecto nombra en pypi.org el workflow que lo sube como publicador de confianza (**Your projects → Manage → Publishing**):

| Proyecto | Workflow | Job | Entorno |
| ------- | -------- | --- | ----------- |
| `provisa-client`, `provisa-notebook`, `provisa-sdk`, `provisa-duckdb-ext` | `build-dmg.yml` | `publish-pypi` | cualquiera |
| `provisa-pyspark` | `build-dmg.yml` | `publish-pypi` | `pypi` |
| `provisa-python-runtime` | `build-dmg.yml` | `publish-python-runtime-pypi` | `pypi-python-runtime` |
| `provisa-spacy-en-core-web-sm` | `build-dmg.yml` | `publish-spacy-model-pypi` | `pypi-spacy-model` |
| `provisa` | `build-dmg.yml` | `publish-provisa-pypi`, después de `publish-pypi` (fija `provisa-notebook`) | cualquiera |
| `provisa-pg-ext` | `build-pg-extensions.yml` | `publish-pypi` | cualquiera |

Los jobs `publish-pypi` y `publish-provisa-pypi` se ejecutan en el entorno de GitHub `pypi`, `publish-python-runtime-pypi` en `pypi-python-runtime` y `publish-spacy-model-pypi` en `pypi-spacy-model`: PyPI permite un publicador pendiente por repositorio, workflow y entorno, y un token de ese entorno satisface los publicadores pendientes registrados con el entorno `pypi` o con cualquier entorno. Un proyecto que aún no está en PyPI recibe un publicador pendiente con el mismo workflow. Las subidas se ejecutan solo en una versión (una ejecución iniciada en su etiqueta con `publish` marcado), después de que cada tramo haya compilado, y la versión deja de ser borrador solo cuando tienen éxito. PyPI rechaza un token de publicador de confianza emitido a un workflow reutilizable, así que cada subida es un job del workflow de nivel superior, nunca de un tramo `release-*.yml`.

## Firma y cadena de suministro {: #signing-and-supply-chain }

Lo que lleva cada artefacto de release, tal como lo construyen los workflows de release:

| Artefacto | Firma |
| -------- | --------- |
| `provisa`, `provisa-client`, `provisa-notebook`, `provisa-sdk`, `provisa-pyspark` en PyPI | Atestación PEP 740 firmada con Sigstore por archivo (`attestations: true`), verificable en pypi.org |
| `provisa-pg-ext`, `provisa-duckdb-ext` en PyPI | Atestación PEP 740 firmada con Sigstore por archivo |
| `.jar` del controlador JDBC | Atestación de procedencia de compilación de Sigstore (`actions/attest-build-provenance`) |
| Instaladores `.dmg` de macOS | Firma de código con Developer ID y notarización de Apple |
| Instaladores `.exe` de Windows | Sin firmar |
| `.AppImage` de Linux | Sin firmar |

Instale el servidor con `pip install provisa`; en Linux añada `--extra-index-url https://download.pytorch.org/whl/cpu` para el torch solo de CPU. Cada wheel también se adjunta a la versión de GitHub para los instaladores. La compilación de Windows firma con Authenticode cuando hay un certificado de firma de código configurado (`WINDOWS_CERT_PFX_BASE64`, `WINDOWS_CERT_PFX_PASSWORD`, `WINDOWS_CERT_TIMESTAMP_URL`, leídos por `packaging/windows/build-sfx.ps1`); no hay ninguno configurado, por lo que se distribuye sin firmar.

Dependencias y puertas de CVE:

- Las dependencias de Python están bloqueadas con hashes en `uv.lock`; CI las instala con `uv sync --frozen`.
- El workflow `CVE Audit` (`.github/workflows/cve-audit.yml`) ejecuta `pip-audit` sobre el conjunto bloqueado en cada push a `main`, en cada pull request y semanalmente.
- En el release, las compilaciones de `provisa` y `provisa-client` producen cada una un SBOM CycloneDX y ejecutan `pip-audit` sobre lo que se distribuye. El controlador JDBC se analiza con `grype --fail-on medium`. Un hallazgo hace fallar el job y el release no publica nada, porque las subidas a PyPI y el release de GitHub esperan ambos a estos jobs. Los SBOM y los informes de CVE se adjuntan a cada release.
- Los instaladores de escritorio compilan el wheel de `provisa` desde el código fuente en el runner del release y resuelven sus dependencias con `pip` en tiempo de compilación, no desde `uv.lock`; la puerta de CVE del release analiza el conjunto bloqueado, no las dependencias incluidas en los instaladores.
- `packaging/pypi/requirements-embedded.lock` es una resolución de `provisa[embedded]` fijada por hash para réplicas air-gapped (véase `packaging/pypi/MIRROR-CHECKLIST.md`). Se regenera a mano, no en cada release.

## Secretos requeridos del repositorio {: #required-repository-secrets }

Configure los siguientes en **Settings → Secrets → Actions**:

| Secreto | Requerido para | Descripción |
| -------- | ------------- | ------------- |
| `APPLE_CERT_P12_BASE64` | Builds firmados | Archivo de certificado `.p12` codificado en Base64 (ver más abajo) |
| `APPLE_CERT_P12_PASSWORD` | Builds firmados | Contraseña definida al exportar el `.p12` desde Keychain Access |
| `APPLE_DEVELOPER_ID` | Builds firmados | Nombre completo del certificado: `Developer ID Application: Your Name (TEAMID)` |
| `APPLE_NOTARYTOOL_APPLE_ID` | Builds notarizados | Correo electrónico del Apple ID |
| `APPLE_NOTARYTOOL_PASSWORD` | Builds notarizados | Contraseña específica de la app desde appleid.apple.com (no su contraseña de inicio de sesión) |
| `APPLE_NOTARYTOOL_TEAM_ID` | Builds notarizados | ID de equipo de Apple de 10 caracteres |

Los builds sin estos secretos se completan correctamente pero producen un DMG sin firmar/sin notarizar (los usuarios verán una advertencia de Gatekeeper).

## Exportar el certificado .p12 {: #exporting-the-p12-certificate }

1. Abra **Keychain Access** → llavero de inicio de sesión → **My Certificates**
2. Busque **Developer ID Application: Your Name (TEAMID)** y expándalo para confirmar que la clave privada está anidada debajo
3. Seleccione tanto el certificado como su clave privada → clic derecho → **Export 2 Items** → guarde como `.p12` → defina una contraseña segura
4. Codifique en Base64 y copie al portapapeles:

   ```bash
   base64 -i YourCert.p12 | pbcopy
   ```

5. Péguelo como el valor de `APPLE_CERT_P12_BASE64`; defina `APPLE_CERT_P12_PASSWORD` con la contraseña del paso 3

## Encontrar el nombre de su certificado {: #finding-your-certificate-name }

```bash
security find-identity -v -p codesigning | grep "Developer ID Application"
```

Copie la cadena completa entre comillas. Esa cadena es el valor de `APPLE_DEVELOPER_ID`.

## Eliminar una etiqueta incorrecta {: #deleting-a-bad-tag }

```bash
git tag -d v1.2.3-alpha.1
git push origin :refs/tags/v1.2.3-alpha.1
```

Luego elimine el GitHub Release correspondiente en la interfaz antes de volver a etiquetar.
