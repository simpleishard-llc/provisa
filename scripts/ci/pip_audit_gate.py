# Copyright (c) 2026 Kenneth Stott
# Canary: 69eca12f-173b-444e-b0ab-c26b27f6942c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The gate on a pip-audit JSON report of the locked dependency set.

``pip_audit_gate.py REPORT.json STATUS`` takes the report and pip-audit's exit status. It fails when:

- the report audited nothing or skipped any dependency. pip-audit exits 0 on a skipped dependency
  (one it could not look up, such as a local version like ``torch==2.15.0+cpu`` against PyPI's
  JSON API), so without this a package drops out of the audit silently;
- pip-audit exited with a status other than 0 (clean) or 1 (findings), or with 1 and no finding:
  the audit itself failed;
- an advisory is found that ACCEPTED does not name;
- an advisory ACCEPTED names now has a fixed version: the fix is to upgrade, not to accept;
- an ACCEPTED entry matches no advisory found, so the list never outlives what it excuses.

ACCEPTED names, per package, an advisory (its id or any alias) that no released version fixes,
with whether Provisa reaches the vulnerable path. Only an advisory with an empty ``fix_versions``
can be accepted.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

#: package -> advisory id -> why it ships while no release fixes it. Every orjson release up to
#: the latest (3.13.0, 2026-10-07) is affected and none of the three has a first patched version.
ACCEPTED: dict[str, dict[str, str]] = {
    "orjson": {
        "PYSEC-2026-4403": (
            "orjson.loads() key-hash collision. No Provisa module imports orjson; it stays locked "
            "by pyproject.toml, trino, langsmith and langgraph-sdk. REACHED through trino: it reads "
            "every answer of the Trino coordinator with orjson.loads, and a MAP value's keys there "
            "are the source's data. Not reached through rdflib: an uploaded JSON-LD ontology is "
            "read by the standard library (provisa/ontology_import/parse.py). No fixed release."
        ),
        "PYSEC-2026-4405": (
            "orjson.loads() of a released memoryview. No Provisa module imports orjson, and none "
            "hands a library that does a memoryview to parse. No fixed release."
        ),
        "PYSEC-2026-4406": (
            "orjson.dumps() heap overflow closing nested arrays in compact output. No Provisa "
            "module imports orjson (provisa/api/json_response.py writes its JSON), and an uploaded "
            "JSON-LD ontology's @json value is written by the standard library (provisa/"
            "ontology_import/parse.py). orjson.dumps is REACHED still through rdflib's writers, "
            "never with an array nested by a caller in compact output: a SPARQL JSON answer is "
            "compact with one array of flat rows, and a JSON-LD answer or export is indented. No "
            "fixed release; accepted until one ships, when this gate fails and the lock upgrades."
        ),
    },
    "pillow": {
        "CVE-2026-137940": (
            "ImageMath integer divide or modulo of INT32_MIN by -1 traps the process. No Provisa "
            "module imports PIL; pillow is locked only by matplotlib and python-pptx, and neither "
            "calls ImageMath (no ImageMath, lambda_eval or unsafe_eval in their sources), so no "
            "path reaches it. Every release up to the latest (13.0.0) is affected. No fixed "
            "release; accepted until one ships, when this gate fails and the lock upgrades."
        ),
    },
}

#: pip-audit's exit statuses: 0 no finding, 1 a finding (or an error, told apart by the report).
_CLEAN, _FOUND = 0, 1


def _names(vuln: dict) -> set[str]:
    return {vuln["id"], *vuln.get("aliases", [])}


def violations(report: dict, status: int, accepted: dict[str, dict[str, str]]) -> list[str]:
    deps = report["dependencies"]
    if not deps:
        return ["the report audited no dependencies"]
    problems = [f"{d['name']}: skipped ({d['skip_reason']})" for d in deps if "skip_reason" in d]
    findings = [(d["name"].lower(), v) for d in deps for v in d.get("vulns", [])]
    if status not in (_CLEAN, _FOUND):
        problems.append(f"pip-audit exited {status}")
    if status == _FOUND and not findings:
        problems.append("pip-audit exited 1 with no finding in its report: the audit failed")
    matched: set[tuple[str, str]] = set()
    for package, vuln in findings:
        hits = sorted(_names(vuln) & set(accepted.get(package, {})))
        if not hits:
            problems.append(f"{package}: {vuln['id']} {_names(vuln)} (not in ACCEPTED)")
            continue
        matched.update((package, h) for h in hits)
        if vuln["fix_versions"]:
            problems.append(
                f"{package}: {vuln['id']} is fixed in {vuln['fix_versions']}: upgrade, and "
                "remove it from ACCEPTED"
            )
    for package, ids in sorted(accepted.items()):
        for advisory in sorted(ids):
            if (package, advisory) not in matched:
                problems.append(f"ACCEPTED names {package} {advisory}, which no finding matches")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        raise SystemExit("usage: pip_audit_gate.py REPORT.json PIP_AUDIT_EXIT_STATUS")
    report = json.loads(Path(argv[0]).read_text())
    problems = violations(report, int(argv[1]), ACCEPTED)
    audited = [d for d in report["dependencies"] if "skip_reason" not in d]
    print(f"audited {len(audited)} dependencies")
    for package, ids in sorted(ACCEPTED.items()):
        for advisory, why in sorted(ids.items()):
            print(f"ACCEPTED {package} {advisory}: {why}")
    for problem in problems:
        print(f"FAIL {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
