# Copyright (c) 2026 Kenneth Stott
# Canary: 41658f5f-455a-4796-821a-d4165ac5f335
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Run every check a named demo has to pass, and report what is missing.

    python scripts/check_demo.py <name>

Each check is the one the repo already has, run for this demo alone:

  tests       tests/unit/test_named_demo_tour.py's cases for the demo: every step names what the
              demo has, has its words in every language, and the tour ends on a landing page
              and tests/unit/test_named_demo_columns.py's
  examples    each queries/*.graphql valid against the demo's tables and views, as
              tests/unit/test_named_demo_example_queries.py builds their schema, with the GraphQL
              types of its entities (REQ-2281: each term's entity block, its hub, values and link
              tables, once built)
  cypher      each Cypher statement the demo ships (a tour step's cypher, a queries/*.cypher file)
              in the labels Cypher serves (Domain:Table, never the GraphQL type's S__Table; an
              entity's hub Entities:<Entity>) and compiled to SQL against the demo's model, as
              tests/unit/test_named_demo_tour.py builds its label map
  card        demo.yaml as scripts/gen-site-demos.mjs reads it (published, title, description, a
              screenshot beside it), and the site page in step with it; and its video's tagline
  images      each image step's picture a PNG beside tour.yaml, as the tour serves it
              (provisa.core.demo.tour_image)
  bundle      requires_provisa a Provisa version (scripts/demo_bundle.py's rule), and the
              directory one this Provisa reads (provisa.core.demo_bundles.check_directory)
  config      config.yaml parsed as a demo open parses a template's seed, under this checkout's
              ProvisaConfig (check_config); scripts/demo_bundle.py push refuses a bundle failing it
  run-compose docker-compose.run.yml, for a demo with stores: each service labelled with the
              demo and its role, each store with where config.yaml reads it, every port on the
              loopback, and each store of a type the sandbox tier's node shares
              (scripts/demo_stores.py SHARED_TYPES) with the suffix config.yaml names its data with
              (ns_env) and, for Postgres and MongoDB, its access script
  locales     the tour's words translated in every locale, not the English left in place
  regions     a published demo in regions (demo.yaml regions) one the regions sandbox tier serves:
              named in PROVISA_SANDBOX_REGIONS_DEMOS (packaging/linux/first-launch.sh), the list
              the UI server routes to that tier by (provisa/ui_server.py)

Exits 1 when any check found something missing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NAMED = ROOT / "demo" / "named"
LOCALES = ROOT / "provisa-ui" / "src" / "i18n" / "locales"
_TESTS = ("tests/unit/test_named_demo_tour.py", "tests/unit/test_named_demo_columns.py")
#: The store roles the sandbox tier's node finds by label (scripts/demo_stores_sync.sh).
STORE_ROLES = ("rdb", "vector", "document", "search", "graph")
_STORE_LABELS = ("com.provisa.demo.host_env", "com.provisa.demo.port_env", "com.provisa.demo.port")
#: The shared store types whose data the node loads with the demo's roles and grants: their access
#: script (com.provisa.demo.access) is required (scripts/demo_stores.py loads it).
_SHARED_ACCESS = ("postgres", "mongo")
INSTALL = ROOT / "packaging" / "linux" / "first-launch.sh"


def demo_cases(collected: list[str], name: str) -> list[str]:
    """The test ids of ``collected`` that are this demo's: the parametrized cases whose id is its
    name, and the check that the demo is among those there are."""
    return [
        node
        for node in collected
        if node.endswith(f"[{name}]") or node.endswith("::test_there_is_a_demo_tour_to_check")
    ]


def check_tests(name: str) -> list[str]:
    run = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider"]
    listed = subprocess.run(
        [*run, "--collect-only", "-q", *_TESTS], cwd=ROOT, capture_output=True, text=True
    )
    if listed.returncode != 0:
        return [f"the demo tests did not collect:\n{listed.stdout}{listed.stderr}"]
    cases = demo_cases(listed.stdout.split(), name)
    if not any(case.endswith(f"[{name}]") for case in cases):
        return [f"no test case is {name}'s: it has no tour.yaml or no config.yaml"]
    result = subprocess.run([*run, "-q", *cases], cwd=ROOT, capture_output=True, text=True)
    if result.returncode != 0:
        return [f"the demo's test cases failed:\n{result.stdout[-6000:]}"]
    return []


def check_examples(home: Path) -> list[str]:
    from graphql import parse, validate

    from tests.unit.test_named_demo_example_queries import _views_schema

    queries = sorted((home / "queries").glob("*.graphql"))
    if not queries:
        return ["queries/ holds no example query"]
    admin = {
        "id": "org_admin",
        "capabilities": [],
        "domain_access": ["*", "meta", "ontology", "ops"],
    }
    schema = _views_schema(home, admin, include_tables=True)
    problems = []
    for query in queries:
        errors = validate(schema, parse(query.read_text()))
        problems += [f"queries/{query.name}: {e.message}" for e in errors]
    return problems


def check_cypher(home: Path) -> list[str]:
    from tests.unit.test_named_demo_tour import _PREFIXED_LABEL, _compile_cypher, _surface

    statements = [
        (f"tour.yaml: step {step['key']}", step["cypher"])
        for step in (
            yaml.safe_load((home / "tour.yaml").read_text())["steps"]
            if (home / "tour.yaml").is_file()
            else []
        )
        if "cypher" in step
    ]
    statements += [
        (f"queries/{q.name}", q.read_text()) for q in sorted((home / "queries").glob("*.cypher"))
    ]
    if not statements:
        return []
    _paths, _methods, label_map = _surface(yaml.safe_load((home / "config.yaml").read_text()))
    problems = []
    for where, cypher in statements:
        prefixed = _PREFIXED_LABEL.findall(cypher)
        if prefixed:
            problems.append(
                f"{where}: {', '.join(prefixed)} is no label Cypher serves (Domain:Table)"
            )
            continue
        try:
            _compile_cypher(cypher, label_map)
        except Exception as refused:  # the statement's own error, reported against its step
            problems.append(f"{where}: {type(refused).__name__}: {refused}")
    return problems


def check_card(home: Path) -> list[str]:
    spec = yaml.safe_load((home / "demo.yaml").read_text()) or {}
    problems = []
    if spec.get("published") is not True:
        problems.append("demo.yaml: published is not true, so the demo has no card")
    for key in ("title", "description", "screenshot"):
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            problems.append(f"demo.yaml: no {key}")
    shot = spec.get("screenshot")
    if isinstance(shot, str) and shot.strip() and not (home / shot).is_file():
        problems.append(f"demo.yaml: screenshot {shot} is not beside it")
    video = spec.get("video")
    tagline = video.get("tagline") if isinstance(video, dict) else None
    if not isinstance(tagline, str) or not tagline.strip():
        problems.append("demo.yaml: no video tagline")
    if not problems:
        site = subprocess.run(
            ["node", "scripts/gen-site-demos.mjs", "--check"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        if site.returncode != 0:
            problems.append(
                "site/demos.html is not in step (node scripts/gen-site-demos.mjs): "
                + (site.stdout + site.stderr).strip()
            )
    return problems


def check_images(home: Path) -> list[str]:
    from provisa.core.demo import tour_image

    tour = home / "tour.yaml"
    if not tour.is_file():
        return []
    problems = []
    for step in (yaml.safe_load(tour.read_text()) or {}).get("steps") or []:
        if "image" not in step:
            continue
        try:
            tour_image(home, step["image"])
        except ValueError as refused:
            problems.append(f"tour.yaml: step {step['key']}: {refused}")
            continue
        if (home / step["image"]).read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
            problems.append(f"tour.yaml: step {step['key']}: {step['image']} is not a PNG")
    return problems


#: What a demo can use that only a newer Provisa runs, with the first release carrying it: a demo
#: using one needs requires_provisa at least that release, or an older Provisa loads its bundle and
#: fails at query time. Raise DEMO_FORMAT (provisa/core/demo_bundles.py) with each entry.
_FEATURES = (
    ("roles with parents, or grants naming data_steward (REQ-2155)", "0.1.0a496"),
    ("a code export taking inputs (REQ-2100)", "0.1.0a496"),
    ("roles listing what they hold of their parents' rights (REQ-2155)", "0.1.0a497"),
    ("a setup scanning a document for terms, carried in its bundle (REQ-2201)", "0.1.0a499"),
    ("a term declaring an entity, its entity block (REQ-2281)", "0.1.0a517"),
)
_INPUTS = re.compile(r"\binputs\b")


def _uses_role_parents(home: Path) -> bool:
    text = (home / "config.yaml").read_text()
    config = yaml.safe_load(text) or {}
    has_parents = any(r.get("parents") for r in config.get("roles") or [])
    return has_parents or re.search(r"\bdata_steward\b", text) is not None


def _narrows_parents(home: Path) -> bool:
    config = yaml.safe_load((home / "config.yaml").read_text()) or {}
    return any(r.get("parents") for r in config.get("roles") or [])


def _uses_export_inputs(home: Path) -> bool:
    for archive in sorted((home / "code").glob("*.tar.gz")):
        with tarfile.open(archive) as tar:
            for member in tar.getmembers():
                if member.isfile() and member.name.endswith((".py", ".ts", ".js", ".mjs")):
                    extracted = tar.extractfile(member)
                    assert extracted is not None  # a regular file member always extracts
                    text = extracted.read().decode("utf-8", "replace")
                    if _INPUTS.search(text):
                        return True
    return False


def _scans_for_terms(home: Path) -> bool:
    from provisa.api.demo_templates import demo_scans

    return bool(demo_scans(home))


def _declares_entities(home: Path) -> bool:
    from tests.unit.test_named_demo_tour import declared_entities

    return bool(declared_entities(yaml.safe_load((home / "config.yaml").read_text()) or {}))


def _uses(home: Path) -> tuple[bool, bool, bool, bool, bool]:
    """Whether this demo uses each _FEATURES entry, in its order."""
    return (
        _uses_role_parents(home),
        _uses_export_inputs(home),
        _narrows_parents(home),
        _scans_for_terms(home),
        _declares_entities(home),
    )


def _features_used(home: Path) -> list[str]:
    """The first release of each _FEATURES entry this demo uses."""
    return [first for (_, first), uses in zip(_FEATURES, _uses(home)) if uses]


def needed_release(home: Path) -> str | None:
    """The first release carrying every feature the demo uses; None when it uses none."""
    from provisa.core import demo_bundles as bundles

    firsts = _features_used(home)
    return max(firsts, key=bundles.provisa_version_key) if firsts else None


def check_features(home: Path, required: str) -> list[str]:
    """The features this demo uses that come after ``required``, one problem each."""
    from provisa.core import demo_bundles as bundles

    return [
        f"demo.yaml: requires_provisa {required} is older than {first}, which {feature} needs"
        for (feature, first), uses in zip(_FEATURES, _uses(home))
        if uses and bundles.provisa_version_key(required) < bundles.provisa_version_key(first)
    ]


def check_bundle(home: Path) -> list[str]:
    from provisa.core import demo_bundles as bundles

    required = (yaml.safe_load((home / "demo.yaml").read_text()) or {}).get("requires_provisa")
    if not isinstance(required, str):
        return ["demo.yaml: no requires_provisa (the oldest Provisa it runs on)"]
    try:
        bundles.provisa_version_key(required)
        bundles.check_directory(home)
    except bundles.BundleError as e:
        return [f"demo.yaml: {e}"]
    return check_features(home, required)


#: A store config.yaml declares whose whole address a variable gives: ``url: ${env:NAME}``.
_ADDRESS_VAR = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}")


def _region_store_addresses(config: dict) -> dict[str, str]:
    """For a demo in regions, each region store's address variable (a store whose ``url`` is just
    ``${env:NAME}``, named by a ``regions`` entry) that this process does not hold -- a regions
    node is given them (packaging/linux/first-launch.sh) -- as an address of the kind its region
    role needs (provisa.core.regions: a cache is Redis, every other role a PostgreSQL server), on
    a host that cannot resolve (``<name>.unset.invalid``). Nothing connects while the config is
    parsed."""
    roles: dict[str, str] = {}
    for region in config.get("regions") or []:
        for role, store in region.items():
            if role not in ("id", "engine") and isinstance(store, str):
                roles[store] = role
    addresses: dict[str, str] = {}
    for store in config.get("stores") or []:
        match = _ADDRESS_VAR.fullmatch(str(store.get("url", "")))
        if not match or store.get("id") not in roles or match.group(1) in os.environ:
            continue
        host = f"{match.group(1).lower()}.unset.invalid"
        if roles[store["id"]] == "cache":
            addresses[match.group(1)] = f"redis://{host}:6379"
        else:
            addresses[match.group(1)] = f"postgresql://{host}/check"
    return addresses


def check_config(home: Path) -> list[str]:
    """``home``'s config.yaml (a checkout's demo directory or an unpacked bundle) parsed as a demo
    open parses its template's seed (provisa.api.demo_templates._demo_config, REQ-2006), under this
    checkout's ProvisaConfig: a model this Provisa refuses -- a relation_kind it retired (cloud-dev,
    2026-12-05: storefront's bundle still said ``association``) -- fails here, before the bundle is
    published, never at a visitor's open. The stores' data names are the build's
    (store_namespaces); a region store's address only a regions node holds is one that cannot
    resolve (_region_store_addresses). Any other variable the config reads with no default that
    this process does not hold fails the check, as it fails the open."""
    from provisa.api.demo_templates import _demo_config
    from provisa.core.demo_bundles import store_namespaces

    values = store_namespaces(home)
    values.update(_region_store_addresses(yaml.safe_load((home / "config.yaml").read_text()) or {}))
    try:
        _demo_config(f"check-{home.name}", home, values)
    except (ValueError, KeyError) as refused:  # pydantic's ValidationError is a ValueError
        return [f"config.yaml: this Provisa refuses it: {refused}"]
    return []


def _shared_type(role: str | None, image: str) -> str | None:
    """The shared store type the sandbox tier's node runs a service of this role and image as."""
    from scripts.demo_stores import SHARED_TYPES

    return next(
        (t for (r, prefix), t in SHARED_TYPES.items() if r == role and image.startswith(prefix)),
        None,
    )


def check_run_compose(home: Path, name: str) -> list[str]:
    run = home / "docker-compose.run.yml"
    if not run.is_file():
        if (home / "docker-compose.yml").is_file():
            return ["no docker-compose.run.yml: the stores of docker-compose.yml run from it"]
        return []
    config = (home / "config.yaml").read_text()
    problems = []
    for service, spec in (yaml.safe_load(run.read_text()).get("services") or {}).items():
        labels = spec.get("labels") or {}
        if labels.get("com.provisa.demo") != name:
            problems.append(f"{service}: not labelled com.provisa.demo: {name}")
        role = labels.get("com.provisa.demo.role")
        if not role:
            problems.append(f"{service}: no com.provisa.demo.role label")
        if role in STORE_ROLES:
            for label in _STORE_LABELS:
                if not labels.get(label):
                    problems.append(f"{service}: a store with no {label} label")
            for label in _STORE_LABELS[:2]:
                variable = labels.get(label)
                if variable and f"${{env:{variable}" not in config:
                    problems.append(f"{service}: config.yaml does not read {variable}")
        shared = _shared_type(role, str(spec.get("image", "")))
        if shared is not None:
            ns = labels.get("com.provisa.demo.ns_env")
            if not ns:
                problems.append(
                    f"{service}: a shared {shared} store with no com.provisa.demo.ns_env label"
                )
            elif f"${{env:{ns}" not in config:
                problems.append(f"{service}: config.yaml does not name its data with {ns}")
            if shared in _SHARED_ACCESS:
                access = labels.get("com.provisa.demo.access")
                if not access:
                    problems.append(
                        f"{service}: a shared {shared} store with no com.provisa.demo.access label"
                    )
                elif not (home / access).is_file():
                    problems.append(f"{service}: its access script {access} is not in the demo")
        for port in spec.get("ports") or []:
            if not str(port).startswith("127.0.0.1:"):
                problems.append(f"{service}: port {port} is not on the loopback (127.0.0.1:)")
    return problems


def check_locales(name: str, home: Path, locales: Path = LOCALES) -> list[str]:
    if not (home / "tour.yaml").is_file():
        return []  # toured by the core tour (demo.yaml tour: core): no words of its own
    keys = [s["key"] for s in yaml.safe_load((home / "tour.yaml").read_text())["steps"]]

    def words(locale: str) -> dict:
        tour = json.loads((locales / locale / "tour.json").read_text())["tour"]
        return {
            **{f"steps.{k}": tour["steps"].get(k) for k in keys},
            f"demos.{name}": tour["demos"].get(name),
        }

    english = words("en")
    problems = []
    for locale in sorted(p.name for p in locales.iterdir() if p.is_dir() and p.name != "en"):
        same = [key for key, value in words(locale).items() if value and value == english[key]]
        if same:
            problems.append(f"{locale}: still the English words for {', '.join(same)}")
    return problems


def regions_demos(install: Path = INSTALL) -> frozenset[str]:
    """The demos the install's regions sandbox tier serves: its PROVISA_SANDBOX_REGIONS_DEMOS, each
    entry a demo and the region its node serves (``retail=us``; provisa/ui_server.py)."""
    found = re.search(r'PROVISA_SANDBOX_REGIONS_DEMOS:\s*"([^"]*)"', install.read_text())
    if found is None:
        raise ValueError(f"{install.relative_to(ROOT)} sets no PROVISA_SANDBOX_REGIONS_DEMOS")
    return frozenset(entry.split("=", 1)[0] for entry in found.group(1).split(",") if entry)


def check_regions(name: str, home: Path, listed: frozenset[str] | None = None) -> list[str]:
    spec = yaml.safe_load((home / "demo.yaml").read_text()) or {}
    if not spec.get("published") or not spec.get("regions"):
        return []
    if name in (regions_demos() if listed is None else listed):
        return []
    return [
        "demo.yaml: in regions, but not one PROVISA_SANDBOX_REGIONS_DEMOS names "
        f"({INSTALL.relative_to(ROOT)})"
    ]


def checks(name: str, home: Path) -> dict[str, Callable[[], list[str]]]:
    return {
        "tests": lambda: check_tests(name),
        "examples": lambda: check_examples(home),
        "cypher": lambda: check_cypher(home),
        "card": lambda: check_card(home),
        "images": lambda: check_images(home),
        "bundle": lambda: check_bundle(home),
        "config": lambda: check_config(home),
        "run-compose": lambda: check_run_compose(home, name),
        "locales": lambda: check_locales(name, home),
        "regions": lambda: check_regions(name, home),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run every check a named demo has to pass.")
    parser.add_argument("name", help="the demo's name: its directory under demo/named/")
    args = parser.parse_args(argv)
    home = NAMED / args.name
    if not re.fullmatch(r"[a-z][a-z0-9]*", args.name) or not (home / "config.yaml").is_file():
        print(f"no named demo {args.name!r}: demo/named/{args.name}/config.yaml is not there")
        return 1
    missing = 0
    for check, run in checks(args.name, home).items():
        problems = run()
        print(f"{'ok  ' if not problems else 'FAIL'} {check}")
        for problem in problems:
            print(f"     {problem}")
        missing += len(problems)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
