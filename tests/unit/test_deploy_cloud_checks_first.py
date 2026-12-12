# Copyright (c) 2026 Kenneth Stott
# Canary: 3a1b7e68-9c69-48a4-af9a-3968c005df1c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""deploy-cloud.sh checks every input, then builds, and only then changes the node.

2026-12-11: the deploy of 516 waited 36 minutes for this machine's slot while the site was down, and
ended with no message at the mail key, half way through its pushes: it ran from a job worktree, which
has no .env. The same worktree has no private plugin, so a deploy that got past the key would have
taken sign-up and billing off the node and reported success.

The whole script runs here from a git worktree of a stand-in primary checkout, which alone holds the
.env and the plugin. gcloud, heavy.sh, curl and the build tools are stubs that record what they are
asked, in order; nothing outside the test's folder is reached.

deploy-cloud-release.sh runs the same way, up to the start of its installer on the node: from a
checkout without the plugin it installed the release, which carries none, and passed."""

# Requirements: REQ-1989, REQ-2006

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_PRICES = [
    f"STRIPE_PRICE_{egress}{plan}"
    for egress in ("", "EGRESS_")
    for plan in ("STARTER", "PRO_S", "PRO_M", "PRO_L")
]
_ENV = {
    "PROVISA_EMAIL_API_KEY": "mail-value",
    "ASKAMERICA_API_KEY": "askamerica-value",
    "STRIPE_WEBHOOK_SECRET": "webhook-value",
    "STRIPE_SECRET_KEY": "stripe-value",
    "STRIPE_PUBLISHABLE_KEY": "publishable-value",
    **{key: f"{key.lower()}-value" for key in _PRICES},
}

# The node's answers. A command that reads standard input has it read, or its writer's pipe breaks.
_GCLOUD = r"""#!/bin/bash
verb="$2"
# The registry and what reads it as the engine nodes do.
case "$*" in
  "auth print-access-token --impersonate"*) echo "asked for an engine node's token" >> "$LOG"; [ -z "$NO_ENGINE_TOKEN" ] && echo token; exit ;;
  "auth print-access-token"*) echo token; exit 0 ;;
  "container clusters list"*) echo "10.0.0.9 Y2E="; exit 0 ;;
  "artifacts docker tags list"*) exit 0 ;;
  "artifacts docker tags "*) echo "registry $4 ${*:5}" >> "$LOG"; exit 0 ;;
esac
if [ "$verb" = instances ]; then
  case "$*" in
    *"value(status)"*) echo RUNNING ;;
    *networkIP*) echo 10.0.0.2 ;;
    *"value(name)"*) echo "$4" ;;
    *) exit 9 ;;
  esac
  exit 0
fi
if [ "$verb" = scp ]; then echo "node scp" >> "$LOG"; exit 0; fi
node="$3"
command="${@: -1}"
echo "node $node $(tr '\n' ' ' <<<"$command")" >> "$LOG"
case "$command" in
  *"tee -a"*) sed 's/=.*//; s/^/wrote /' >> "$LOG" ;;
  *"--format"*PROVISA_ZAYCHIK*)
    echo PROVISA_ENGINE=trino
    for key in CLUSTER_PROJECT CLUSTER_LOCATION CLUSTER_NAME CLUSTER_ZONE IMAGE SHARD; do
      echo "PROVISA_ENGINE_$key=x"
    done
    echo PROVISA_ZAYCHIK_IMAGE=x ;;
  *"-d /app/provisa_commercial"*) echo "$NODE_PLUGIN" ;;
  *"grep -q '^OPENROUTER_API_KEY"*) [ "$node" != "$NO_AI_KEY" ] ;;
  *"docker manifest inspect"*) exit "$MANIFEST_RC" ;;
  *"cat /root/.provisa/compose-control-plane.yml"*"sha256sum"*) echo "digest$RANDOM -" ;;
  *"sudo cat /root/.provisa/compose-control-plane.yml"*) cat "$INSTALLED" ;;
  *"cut -d= -f1"*) echo PROVISA_MINIO_BIND_IP ;;
  *"s/^PROVISA_MINIO_BIND_IP=//p"*) echo "$MINIO_IP" ;;
  *compose-minio-1*) printf 'MINIO_ROOT_USER=minio-user\nMINIO_ROOT_PASSWORD=minio-value\n' ;;
  *State.Status*) echo running ;;
  *"f '{{.Config.Image}}' compose-"*) echo provisa/provisa:local ;;
  *"shasum -a 256"*) echo "0000 x" ;;
  *"printenv VITE_ORG_BASE_DOMAIN"*) echo provisa.dev ;;
  *"printenv OTEL_EXPORTER_OTLP_ENDPOINT"*) echo http://collector ;;
  *"import provisa.core.commerce"*) echo True ;;
  *"docker ps --filter"*) echo "compose-provisa-1 Up" ;;
  *"-mindepth 1"*) echo "-v /a:/b" ;;
  *"systemctl is-active google-startup-scripts"*) echo active ;;
  *"sudo fuser "*) exit 1 ;;
  *"docker ps -aq"*) echo sha256:running ;;
  *"systemd-run --unit provisa-release-install"*) exit 1 ;;
esac
"""
_HEAVY = """#!/bin/bash
echo "slot priority=$HEAVY_PRIORITY $(basename "$1")" >> "$LOG"
"$@"
"""
_TOOLS = {
    "gcloud": _GCLOUD,
    "curl": '#!/bin/bash\n[[ "$*" != *"-H @-"* ]] || cat >/dev/null\ncase "$*" in */manifests/*) printf "$ENGINE_IMAGE_CODE" ;;'
    " */pods) echo '{\"items\": []}' ;; *) printf 200 ;; esac\n",
    "npm": "#!/bin/bash\n",
    "node": "#!/bin/bash\necho v22.0.0\n",
    "docker": '#!/bin/bash\n[ -z "$BUILD_RC" ] || exit "$BUILD_RC"\n'
    'for a in "$@"; do case "$a" in type=local,dest=*) d="${a#type=local,dest=}";'
    ' mkdir -p "$d"; touch "$d/provisa-0-manylinux_2_28_$(basename "$d").whl" ;; esac; done\n',
    "unzip": '#!/bin/bash\nmkdir -p "$6/provisa"; touch "$6/provisa/_encoders.so"\n',
    "python3": f'#!/bin/bash\nexec {sys.executable} "$@"\n',
}
_RELEASE = "v0.1.0-alpha.513"
_REGISTRY = "us-central1-docker.pkg.dev/provisa-test-473/provisa"
_ASSET = f"Provisa-{_RELEASE}-linux-x86_64.AppImage"
# The installer the release's terraform plan renders, and the two tools the render and its check ask.
_STARTUP = f"""#!/bin/bash
gh_base="https://github.com/simpleishard-llc/provisa/releases/download/{_RELEASE}"
curl -fSL "$gh_base/{_ASSET}" -o /opt/Provisa.AppImage
export PROVISA_VERSION="{_RELEASE}"
export PROVISA_ENGINE_IMAGE="{_REGISTRY}/provisa-trino-engine:{_RELEASE}"
export PROVISA_ZAYCHIK_IMAGE="{_REGISTRY}/provisa-zaychik:{_RELEASE}"
/opt/Provisa.AppImage --role control-plane
"""
_PLAN = {
    "resource_changes": [
        {
            "address": "google_compute_instance.coordinator",
            "change": {
                "actions": ["update"],
                "after": {"metadata": {"startup-script": _STARTUP}},
            },
        }
    ]
}
_RELEASE_TOOLS = {
    "gh": f"#!/bin/bash\necho {_ASSET}\n",
    "terraform": '#!/bin/bash\n[ "$1" != show ] || cat "$PLAN"\n',
}
# The checkout's venv: the dependency set's stage, and the walk of the demos.
_PYTHON = (
    "#!/bin/bash\n"
    'if [ "$2" = stage ]; then mkdir -p "$4"; echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa; else echo "walk" >> "$LOG"; fi\n'
)
# What changes the node or the registry: every other command only reads them.
_CHANGES = re.compile(
    r"^node scp|^registry |tee -a|sed -i|sudo (rm|mv|cp|mkdir|install|tar) |sh -c 'rm "
    r"|docker (pull|build|start|stop|restart|rm|create) |systemctl (restart|start|enable)"
)


def _executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


class _Deploy:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.primary = tmp_path / "primary"
        self.worktree = tmp_path / "worktree"
        self.log = tmp_path / "log"
        self.env = dict(_ENV)
        self.plugin = True
        self.answers = {"NODE_PLUGIN": "yes", "MINIO_IP": "10.0.0.4", "MANIFEST_RC": "0"}
        self.answers |= {"NO_AI_KEY": "", "BUILD_RC": ""}
        self.answers |= {"NO_ENGINE_TOKEN": "", "ENGINE_IMAGE_CODE": "200"}
        # The compose as first-launch.sh's heredoc writes it on a node.
        text = (_REPO / "packaging" / "linux" / "first-launch.sh").read_text()
        text = text[text.index("write_control_plane_compose() {") :]
        text = text[text.index("\nservices:\n") : text.index("\n}\n")]
        self.installed = text.replace("\\$", "$")

    def _git(self, *args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
        subprocess.run(
            ["git", *identity, "-C", str(self.primary), *args],
            check=True,
            capture_output=True,
            env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin", "HOME": str(self.tmp)},
        )

    def _release(self) -> None:
        """The release's tag, and the deployment's terraform directory, in the primary checkout."""
        module = self.primary / "terraform" / "gcp-saas"
        (module / ".terraform" / "providers").mkdir(parents=True)
        (module / "main.tf").write_text("")
        self._git("add", "terraform/gcp-saas/main.tf")
        self._git("commit", "--quiet", "--message", "release")
        self._git("tag", _RELEASE)
        self._git("remote", "add", "origin", str(self.primary))
        (module / "terraform.tfstate").write_text("{}")
        (module / "terraform.tfvars").write_text(
            'provisa_version = "x"\nengine_image = "x"\nzaychik_image = "x"\n'
        )
        (self.tmp / "plan.json").write_text(json.dumps(_PLAN))
        for name, text in _RELEASE_TOOLS.items():
            _executable(self.tmp / "bin" / name, text)

    def run_release(self) -> tuple[subprocess.CompletedProcess, list[str]]:
        return self.run(_RELEASE, script="deploy-cloud-release.sh")

    def run(
        self, target: str, script: str = "deploy-cloud.sh"
    ) -> tuple[subprocess.CompletedProcess, list[str]]:
        self.primary.mkdir()
        self._git("init", "--quiet")
        self._git("commit", "--quiet", "--allow-empty", "--message", "c")
        # The release whose engine images a source deploy pins: the checkout's nearest tag.
        self._git("tag", "v0.1.0-alpha.512")
        self._git("worktree", "add", "--quiet", str(self.worktree))
        if script == "deploy-cloud-release.sh":
            self._release()
        (self.primary / ".env").write_text("".join(f"{k}={v}\n" for k, v in self.env.items()))
        if self.plugin:
            plugin = self.primary / ".claude" / "commercial"
            (plugin / "provisa_commercial").mkdir(parents=True)
            (plugin / "deploy-plugin.sh").write_text("")
        for name in (
            "scripts packaging config demo vendor observability terraform provisa"
            " docker-compose.app.yml docker-compose.observability.yml"
        ).split():
            (self.worktree / name).symlink_to(_REPO / name)
        (self.worktree / ".nvmrc").write_text("22.0.0\n")
        dist = self.worktree / "provisa-ui" / "dist"
        for name in ("assets", "voyager", "swagger-ui"):
            (dist / name).mkdir(parents=True)
        for name in ("index.html", "auth-relay.html"):
            (dist / name).write_text("")
        _executable(self.worktree / ".venv" / "bin" / "python", _PYTHON)
        _executable(self.tmp / ".provisa-agent" / "heavy.sh", _HEAVY)
        for name, text in _TOOLS.items():
            _executable(self.tmp / "bin" / name, text)
        (self.tmp / "installed.yml").write_text(self.installed)
        self.log.touch()
        done = subprocess.run(
            ["bash", str(self.worktree / "scripts" / script), target],
            capture_output=True,
            text=True,
            timeout=120,
            env={
                "PATH": f"{self.tmp}/bin:/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
                "HOME": str(self.tmp),
                "NVM_DIR": str(self.tmp / "no-nvm"),
                "LOG": str(self.log),
                "INSTALLED": str(self.tmp / "installed.yml"),
                "PLAN": str(self.tmp / "plan.json"),
                **self.answers,
            },
        )
        output = done.stdout + done.stderr
        for value in (*_ENV.values(), "minio-value"):
            assert value not in output
        return done, self.log.read_text().splitlines()


def _changes(log: list[str]) -> list[int]:
    return [i for i, line in enumerate(log) if _CHANGES.search(line)]


_SLOTS = {"ui": 1, "api": 3, "cfg": 1, "all": 5, "patch": 5}


@pytest.mark.parametrize("target", _SLOTS)
def test_every_local_build_takes_the_slot_first_in_line_before_the_node_changes(tmp_path, target):
    done, log = _Deploy(tmp_path).run(target)
    assert done.returncode == 0, done.stderr
    assert f"== deployed {target}" in done.stdout
    slots = [i for i, line in enumerate(log) if line.startswith("slot ")]
    assert len(slots) == _SLOTS[target], log
    assert all("priority=1 " in log[i] for i in slots), [log[i] for i in slots]
    assert max(slots) < min(_changes(log)), log[min(_changes(log))]
    # Every failed probe here is handled by its step: none is reported as the deploy's end.
    assert "deploy: stopped" not in done.stderr


def test_a_deploy_from_a_worktree_takes_the_keys_and_the_plugin_from_the_primary_checkout(tmp_path):
    done, log = _Deploy(tmp_path).run("patch")
    assert done.returncode == 0, done.stderr
    assert {f"wrote {key}" for key in _ENV} <= set(log)
    assert "== pushing provisa_commercial" in done.stdout
    assert "provisa.core.commerce.enabled() -> True" in done.stdout


def _without(key: str):
    return lambda deploy: deploy.env.pop(key)


def _answer(name: str, value: str):
    return lambda deploy: deploy.answers.__setitem__(name, value)


def _no_plugin(answer: str):
    def change(deploy: _Deploy) -> None:
        deploy.plugin = False
        deploy.answers["NODE_PLUGIN"] = answer

    return change


def _predates_the_object_store(deploy: _Deploy) -> None:
    deploy.installed = deploy.installed.replace("PROVISA_OBJECT_STORE_DIR:?", "OTHER:-")


_PUSHES = ("api", "cfg", "all", "patch")
_REFUSED = [
    *((t, _without("PROVISA_EMAIL_API_KEY"), "PROVISA_EMAIL_API_KEY is not set") for t in _PUSHES),
    *((t, _without("ASKAMERICA_API_KEY"), "ASKAMERICA_API_KEY is not set") for t in _PUSHES),
    ("sandbox-reset", _without("ASKAMERICA_API_KEY"), "ASKAMERICA_API_KEY is not set"),
    *((t, _without("STRIPE_PRICE_PRO_M"), "STRIPE_PRICE_PRO_M") for t in (*_PUSHES, "reset")),
    *(
        (t, _no_plugin("yes"), "this deploy carries none")
        for t in ("ui", *_PUSHES, "sandbox-reset")
    ),
    ("patch", _no_plugin(""), "does not say whether it runs one"),
    *(
        (t, _answer("NO_AI_KEY", "provisa-saas-sandbox"), "has no OPENROUTER_API_KEY")
        for t in (*_PUSHES, "sandbox-reset")
    ),
    *(
        (t, _answer("MANIFEST_RC", "1"), "is not on the registry as provisa-saas-sandbox reads it")
        for t in ("api", "all", "patch")
    ),
    *(
        (t, _answer("ENGINE_IMAGE_CODE", "403"), "provisa-trino-engine:v0.1.0-alpha.512 is not on")
        for t in (*_PUSHES, "reset")
    ),
    ("patch", _answer("NO_ENGINE_TOKEN", "1"), "no token of provisa-saas-engine-node@"),
    ("patch", _answer("MINIO_IP", ""), "names no PROVISA_MINIO_BIND_IP"),
    ("patch", _predates_the_object_store, "  PROVISA_OBJECT_STORE_DIR"),
]


@pytest.mark.parametrize(
    ("target", "change", "message"), _REFUSED, ids=[f"{t}-{m}" for t, _c, m in _REFUSED]
)
def test_a_missing_input_is_refused_by_name_before_a_build_or_a_change(
    tmp_path, target, change, message
):
    deploy = _Deploy(tmp_path)
    change(deploy)
    done, log = deploy.run(target)
    assert done.returncode != 0
    assert message in done.stderr, done.stderr
    assert _changes(log) == [], [log[i] for i in _changes(log)]
    assert not [line for line in log if line.startswith("slot ")], log


def test_a_node_that_never_ran_the_plugin_deploys_without_it(tmp_path):
    deploy = _Deploy(tmp_path)
    _no_plugin("no")(deploy)
    done, _log = deploy.run("patch")
    assert done.returncode == 0, done.stderr
    assert "the node deploys without them" in done.stdout


@pytest.mark.parametrize(
    ("answer", "message"),
    [("yes", "this deploy carries none"), ("", "does not say whether it runs one")],
)
def test_a_release_without_the_plugin_is_refused_before_its_install(tmp_path, answer, message):
    deploy = _Deploy(tmp_path)
    _no_plugin(answer)(deploy)
    done, log = deploy.run_release()
    assert done.returncode != 0
    assert message in done.stderr, done.stderr
    assert "== install: release" not in done.stdout
    assert _changes(log) == [], [log[i] for i in _changes(log)]


def test_a_release_whose_demo_image_the_sandbox_vm_cannot_read_is_refused_before_its_install(
    tmp_path,
):
    deploy = _Deploy(tmp_path)
    deploy.answers["MANIFEST_RC"] = "1"
    done, log = deploy.run_release()
    assert done.returncode != 0
    image = f"{_REGISTRY}/provisa-demo:{_RELEASE}"
    assert f"{image} is not on the registry as provisa-saas-sandbox reads it" in done.stderr
    assert _changes(log) == [], [log[i] for i in _changes(log)]


def test_a_release_whose_engine_images_the_nodes_cannot_read_is_refused_before_the_wake(tmp_path):
    deploy = _Deploy(tmp_path)
    deploy.answers["ENGINE_IMAGE_CODE"] = "404"
    done, log = deploy.run_release()
    assert done.returncode != 0
    assert f"{_REGISTRY}/provisa-trino-engine:{_RELEASE} is not on the registry" in done.stderr
    assert not [line for line in log if line.startswith("node ")], log


@pytest.mark.parametrize("change", [lambda deploy: None, _no_plugin("no")], ids=["plugin", "none"])
def test_a_release_with_the_plugin_or_for_a_node_without_it_reaches_its_install(tmp_path, change):
    deploy = _Deploy(tmp_path)
    change(deploy)
    done, log = deploy.run_release()
    # The stand-in node refuses to start the installer: the run ends there, by name.
    assert "install: could not start provisa-release-install" in done.stderr, done.stderr
    assert [line for line in log if "systemd-run" in line], log


def test_an_exit_no_step_names_is_named_with_its_line_and_command(tmp_path):
    deploy = _Deploy(tmp_path)
    deploy.answers["BUILD_RC"] = "7"  # the encoders' build fails and prints nothing
    done, log = deploy.run("patch")
    assert done.returncode == 7
    stopped = [line for line in done.stderr.splitlines() if line.startswith("deploy: stopped")]
    assert len(stopped) == 1, done.stderr
    assert re.match(r"deploy: stopped at deploy-cloud\.sh line \d+, exit 7: ", stopped[0])
    assert _changes(log) == []
