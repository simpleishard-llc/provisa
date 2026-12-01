# Copyright (c) 2026 Kenneth Stott
# Canary: c2f535b9-ea7d-4cab-9869-29dd8a1ef69e
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Trim a capture of the sandbox's API_SALES_ORDER_SRV into this directory's replay fixtures.

    python tests/fixtures/sap_gateway/trim_capture.py <capture dir> tests/fixtures/sap_gateway

The capture directory holds what the sandbox answered, with the APIKey header, read only:
``metadata.xml`` (``$metadata``), ``orders20.json`` (``A_SalesOrder?$top=20``) and
``cat_all.json`` (the catalog service's ``ServiceCollection?$format=json``). The $metadata keeps
three entity sets -- A_SalesOrder, A_SalesOrderItem, A_SalesOrderPrecdgProcFlow -- their types and
the associations between them; everything else is left out.
"""

import json
import re
import sys

src, out = sys.argv[1], sys.argv[2]
t = open(f"{src}/metadata.xml").read()
KEEP_TYPES = {"A_SalesOrderType", "A_SalesOrderItemType", "A_SalesOrderPrecdgProcFlowType"}
KEEP_SETS = {"A_SalesOrder", "A_SalesOrderItem", "A_SalesOrderPrecdgProcFlow"}
assocs = {}
for m in re.finditer(r'<Association Name="([^"]*)".*?</Association>', t, re.S):
    ends = re.findall(r'<End Type="API_SALES_ORDER_SRV\.(\w+)"', m.group(0))
    assocs[m.group(1)] = (m.group(0), set(ends))
kept_assoc = {n for n, (_, ends) in assocs.items() if ends <= KEEP_TYPES}


def keep_type(m):
    name = m.group(1)
    if name not in KEEP_TYPES:
        return ""
    body = m.group(0)

    def nav(n):
        a = re.search(r'Relationship="API_SALES_ORDER_SRV\.(\w+)"', n.group(0)).group(1)
        return n.group(0) if a in kept_assoc else ""

    return re.sub(r"<NavigationProperty [^>]*/>", nav, body)


t = re.sub(r'<EntityType Name="(\w+)".*?</EntityType>', keep_type, t, flags=re.S)
t = re.sub(r'<ComplexType Name="(\w+)".*?</ComplexType>', "", t, flags=re.S)
t = re.sub(
    r'<Association Name="(\w+)".*?</Association>',
    lambda m: m.group(0) if m.group(1) in kept_assoc else "",
    t,
    flags=re.S,
)
t = re.sub(
    r'<EntitySet Name="(\w+)"[^>]*/>', lambda m: m.group(0) if m.group(1) in KEEP_SETS else "", t
)
t = re.sub(
    r'<AssociationSet Name="\w+" Association="API_SALES_ORDER_SRV\.(\w+)".*?</AssociationSet>',
    lambda m: m.group(0) if m.group(1) in kept_assoc else "",
    t,
    flags=re.S,
)
t = re.sub(r"<FunctionImport [^>]*[^/]>.*?</FunctionImport>", "", t, flags=re.S)
t = re.sub(r"<FunctionImport [^>]*/>", "", t)
t = re.sub(r"<Annotations .*?</Annotations>", "", t, flags=re.S)
open(f"{out}/API_SALES_ORDER_SRV.metadata.xml", "w").write(t)
rows = json.load(open(f"{src}/orders20.json"))["d"]["results"]
json.dump({"d": {"results": rows}}, open(f"{out}/A_SalesOrder.json", "w"), indent=1)
cat = json.load(open(f"{src}/cat_all.json"))["d"]["results"]
wanted = [
    r
    for r in cat
    if r["TechnicalServiceName"]
    in ("API_SALES_ORDER_SRV", "API_BUSINESS_PARTNER", "MD_BUSINESSPARTNER_SRV", "API_PRODUCT_SRV")
]
if not any(r["TechnicalServiceName"] == "API_SALES_ORDER_SRV" for r in wanted):
    print("API_SALES_ORDER_SRV not in catalog")
json.dump(
    {"d": {"results": wanted}}, open(f"{out}/CATALOGSERVICE.ServiceCollection.json", "w"), indent=1
)
print(len(t), len(rows), [r["TechnicalServiceName"] for r in wanted], sorted(kept_assoc))
