# Copyright (c) 2026 Kenneth Stott
# Canary: c77fdae6-d57f-4188-a64c-adec07ec9ebe
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The developer quick start's step 3 config is the loader's real shape (REQ-1426).

The step once nested ``tables:`` under its source and listed columns by name alone; the loader
reads tables from the top-level ``tables:`` list, and each column names ``visible_to`` and
declares its ``data_type`` (the config loader assigns no types).
"""

import re
from pathlib import Path

import yaml

from provisa.core.models import ProvisaConfig

_ROOT = Path(__file__).resolve().parents[2]
_QUICKSTART = _ROOT / "docs" / "quickstart.md"
# The step adds its lists to a config the server already runs on; the empty base stands in for it.
_BASE = _ROOT / "config" / "provisa-control-plane-base.yaml"


def _step3_config() -> dict:
    text = _QUICKSTART.read_text()
    step3 = text[text.index("## 3. Connect a data source") : text.index("## 4.")]
    block = re.search(r"```yaml\n(.*?)```", step3, re.S)
    assert block, "quick start step 3 has no yaml block"
    config = yaml.safe_load(_BASE.read_text())
    for key, entries in yaml.safe_load(block.group(1)).items():
        config[key] = [*config[key], *entries]
    return config


def test_quickstart_step3_parses_as_the_loader_reads_it():
    config = ProvisaConfig.model_validate(_step3_config())
    assert [t.table_name for t in config.tables] == ["orders"]
    table = config.tables[0]
    assert table.source_id == "my-pg"
    # REQ-2400: the install runs with domains off, so the table is stored under the default domain.
    assert config.naming.use_domains is False
    assert table.domain_id == config.naming.default_domain
    assert [c.name for c in table.columns] == ["id", "amount", "region", "customer_id"]


def test_quickstart_step3_columns_are_typed_and_granted():
    for column in ProvisaConfig.model_validate(_step3_config()).tables[0].columns:
        assert column.data_type, column.name
        assert column.visible_to, column.name
