# Copyright (c) 2026 Kenneth Stott
# Canary: 8f2c6a17-d3e4-4b90-a6c1-52e9b07d13fa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly page parity: every route of the app has a row in the one table, every row is a route,
and what the UI publishes to read_screen is what the table says."""

# Requirements: REQ-2277

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from provisa.api.mcp import chat, polly_pages
from provisa.api.mcp.prompt_guide import whole

ROOT = Path(__file__).resolve().parents[2]
APP = (ROOT / "provisa-ui/src/App.tsx").read_text()
SCREEN = (ROOT / "provisa-ui/src/mcp/screenState.ts").read_text()

# Rendered by name above the route table (App.tsx: DEMO_ROUTE, SignedOutGate).
OUTSIDE_THE_ROUTES = {"/demos/:name", "/login", "/register"}


def _app_routes() -> set[str]:
    routes = set(re.findall(r'path="(/[^"]*)"', APP))
    # The Admin table's `[path, gate]` rows: the gate is a capability or EVERY_MEMBER (a page that
    # asks no right). A route is a route whatever its gate.
    routes |= set(re.findall(r'\[\s*"(/[^"]*)"\s*,\s*(?:"[a-z_]+"|EVERY_MEMBER)\s*,?\s*\]', APP))
    for mapped in re.findall(r'\{\[("/[^\]]*)\]\.map', APP):
        routes |= set(re.findall(r'"(/[^"]*)"', mapped))
    return routes


def _published(name: str) -> set[str]:
    body = re.search(rf"export const {name}[^=]*= new Set\(\[(.*?)\]\)", SCREEN, re.S)
    assert body is not None, name
    return set(re.findall(r'"(/[^"]*)"', body.group(1)))


def test_the_routes_are_read_from_the_app():
    routes = _app_routes()
    assert {"/tables", "/python", "/notebook", "/context/ontology", "/sparql"} <= routes
    assert len(routes) > 50


def test_every_route_has_a_polly_entry():
    assert _app_routes() - set(polly_pages.PAGES) == set()


def test_every_entry_is_a_route():
    assert set(polly_pages.PAGES) - _app_routes() - OUTSIDE_THE_ROUTES == set()


def test_every_entry_is_in_her_system_prompt():
    for route in polly_pages.PAGES:
        assert f"- {route}: " in chat._SYSTEM


def test_a_route_that_publishes_inputs_says_what_they_are():
    for route in _published("INPUT_ROUTES"):
        assert polly_pages.PAGES[route].reads.startswith("inputs: "), route


def test_a_route_with_an_editor_says_so():
    for route in _published("EDITOR_ROUTES"):
        assert "editor" in polly_pages.PAGES[route].reads, route


@pytest.mark.parametrize(
    "words",
    [
        "view=erd",
        "collapsed=<a,b>",
        "erd-export-svg",
        "flat true (2D) or false (3D)",
        "layout 'auto', 'force' or 'layered'",
        "state.panel 'graph' or 'terms'",
        "product=<id>",
        "press erd-download, then erd-export-svg",
        "layout=<saved layout name>",
        "erd-layout-save-as",
        "tables-model-star",
        "wizard-create",
        "glossary-find-terms-btn",
        "find-terms-start",
        "jdbc-source-driver-select",
    ],
)
def test_she_is_told_how_to_set_each_page(words):
    assert words in chat._SYSTEM


def test_she_can_drive_the_odata_explorer():
    """The OData page was display-only: she could open it and do nothing on it."""
    odata = polly_pages.PAGES["/odata"]
    assert "state.odataUrl" in odata.sets
    assert "for the user to press Run" in odata.sets  # REQ-2114: opened, never run
    assert "autoRun" not in odata.sets
    for option in ("$filter", "$select", "$expand", "$orderby", "$top", "$skip", "$count"):
        assert option in odata.sets, option
    for read in ("set", "url", "status", "rows", "warnings", "error"):
        assert f" {read}," in f" {odata.reads.removeprefix('inputs: ')},", read
    assert "/odata" in _published("INPUT_ROUTES")


def test_the_odata_page_takes_the_payload_she_is_told_of():
    page = (ROOT / "provisa-ui/src/pages/ODataPage.tsx").read_text()
    assert "odataUrl?: string; autoRun?: boolean" in page
    assert 'useScreenInputs("/odata"' in page


def _reads(route: str) -> set[str]:
    """The input names a row's read_screen lists, each without what its parentheses say."""
    listed = polly_pages.PAGES[route].reads.removeprefix("inputs: ")
    return {re.match(r"\w+", part).group() for part in re.split(r",\s*(?![^()]*\))", listed)}


@pytest.mark.parametrize(
    ("route", "keys"),
    [
        ("/tables", {"modeling", "wizardStep", "layout", "layoutUnsaved", "collapsed"}),
        ("/relationships", {"layout", "layoutUnsaved", "collapsed", "discover"}),
        ("/context/ontology", {"findTerms"}),
    ],
)
def test_the_new_screens_inputs_are_named(route, keys):
    """The saved layout (REQ-2189), the modeling wizard (REQ-2199) and Find terms (REQ-2179) are
    published to read_screen; the table names each input so she knows to read it."""
    assert keys <= _reads(route)


@pytest.mark.parametrize(
    ("source", "published"),
    [
        ("components/erd/ErdView.tsx", "layoutUnsaved: saved.unsaved"),
        ("pages/TablesPage.tsx", "modeling: showModeling || null"),
        ("pages/tables/modeling/WizardFrame.tsx", 'useScreenInputs("/tables", { wizardStep:'),
        ("components/admin/GlossaryTab.tsx", "findTerms: findTermsOpen"),
        ("pages/RelationshipsPage.tsx", "discover: discoverAsk ? shownInDialog : null"),
    ],
)
def test_the_page_publishes_what_the_table_names(source, published):
    assert published in (ROOT / "provisa-ui/src" / source).read_text()


def test_she_is_told_read_screen_reports_the_data_node():
    assert "dataNode" in polly_pages.SYSTEM_SECTION
    assert "dataNode" in chat._SYSTEM
    tool = next(t for t in chat._CLIENT_TOOLS if t["name"] == "read_screen")
    assert "dataNode" in tool["description"]


def test_she_reaches_profile_terrain_via_tables_quality_section():
    """REQ-2277 rule (5): Polly reaches the profile terrain through section=quality and the
    View Profile Runs button on /tables. The table documents both so she knows to use them."""
    tables_page = polly_pages.PAGES["/tables"]
    # The quality section is reachable by URL (section=quality).
    assert "section=quality" in tables_page.sets or "section=" in tables_page.sets, (
        "/tables must document section= so Polly can navigate to the Quality tab"
    )
    # The View Profile Runs button's testId is documented so she can click it.
    assert "table-read-view-profile-runs" in tables_page.sets or (
        "table-read-view-profile-runs" in tables_page.what
    ), "/tables must document the table-read-view-profile-runs testId"


# -- tags on screen ------------------------------------------------------------------------------

UI = ROOT / "provisa-ui/src"
_TAG_SOURCES = "\n".join(
    (UI / f).read_text()
    for f in (
        "components/TagControl.tsx",
        "components/TagAssignmentForm.tsx",
        "components/TagCitations.tsx",
    )
)
_TAGS_TAB = (UI / "components/admin/TagsTab.tsx").read_text()


def _in_code(test_id: str, source: str) -> bool:
    """A test id the table names is in the code: literally, or as the template the code builds it
    from (`tag-pill-<tag id>` is `tag-pill-${tag.id}`)."""
    built = test_id.replace("<tag id>", "${tag.id}")
    return f'"{test_id}"' in source or f"`{built}`" in source or f'"{built}"' in source


def _a_citation_list(test_id: str) -> None:
    """The citation list with ``test_id``, and its picker's document, section and Add."""
    cited = (UI / "components/TagCitations.tsx").read_text()
    for built in ("${testId}-picker", "${testId}-document", "${testId}-section", "${testId}-add"):
        assert f"`{built}`" in cited, built
    for suffix in ("-picker-document", "-picker-section", "-picker-add"):
        assert f"{test_id}{suffix}" in chat._SYSTEM, suffix


def test_the_pages_that_show_tag_chips_say_read_screen_reports_their_tags():
    for route in polly_pages.TAG_ROUTES:
        assert polly_pages.PAGES[route].tags, route
        assert "read_screen's tags" in chat._SYSTEM.split(f"- {route}: ", 1)[1].split("\n", 1)[0]


@pytest.mark.parametrize(
    "mount",
    [
        "pages/SourcesPage.tsx",
        "pages/TablesPage.tsx",
        "pages/tables/TableReadView.tsx",
        "components/relationships/RelationshipRow.tsx",
        "pages/CommandsPage.tsx",
        "pages/data-products/ProductHeader.tsx",
        "pages/metrics/MetricDetailPanel.tsx",
        "components/admin/TermReadView.tsx",
        "pages/security/RoleRead.tsx",
        "pages/security/RlsRuleRead.tsx",
        "pages/library/LibraryDetail.tsx",
    ],
)
def test_every_surface_that_mounts_the_tag_control_is_a_tag_page(mount):
    assert "<TagControl" in (UI / mount).read_text()
    assert polly_pages.TAG_ROUTES == tuple(
        r for r in polly_pages.PAGES if polly_pages.PAGES[r].tags
    )


_TAG_CONTROL_IDS = (
    "tag-pill-<tag id>",
    "tag-picker-toggle",
    "tag-option-<tag id>",
    "tag-edit-<tag id>",
    "tag-param-<tag id>",
    "tag-reason-<tag id>",
    "tag-expires-<tag id>",
    "tag-citations-<tag id>",
    "tag-apply-<tag id>",
    "tag-cancel-<tag id>",
)


@pytest.mark.parametrize("test_id", _TAG_CONTROL_IDS)
def test_the_tag_controls_named_are_in_the_code(test_id):
    assert test_id in polly_pages.TAG_CONTROLS
    assert _in_code(test_id, _TAG_SOURCES), test_id


def test_the_assignment_forms_citation_picker_is_named():
    _a_citation_list("tag-citations-<tag id>")


_TAG_EDITOR_IDS = (
    "tags-create-button",
    "tags-scope-bar",
    "tags-reason-policy",
    "tags-expires-policy",
    "tags-param-policy",
    "tags-requires-citation",
    "tags-defined-by",
    "tags-save",
    "tags-delete-<tag id>",
)


@pytest.mark.parametrize("test_id", _TAG_EDITOR_IDS)
def test_the_tag_editors_controls_named_are_in_the_code(test_id):
    assert test_id in polly_pages.PAGES["/admin/tags"].what
    assert _in_code(test_id, _TAGS_TAB), test_id


def test_the_tag_editor_names_its_citation_fields_as_the_form_labels_them():
    tags = polly_pages.PAGES["/admin/tags"].what
    locale = json.loads((UI / "i18n/locales/en/tagCitations.json").read_text())["tagCitations"]
    assert f'"{locale["definitionLabel"]}"' in tags  # Definition source
    assert f'"{locale["requiresCitationLabel"]}"' in tags  # Assignments require a citation
    _a_citation_list("tags-defined-by")
    edit = json.loads((UI / "i18n/locales/en/tagsTab.json").read_text())["tagsTab"]["editTag"]
    assert edit.replace("{{id}}", "<tag id>") in tags  # the row's edit button, by its name


def test_she_is_told_how_to_learn_more_about_a_tag_and_that_an_edit_is_confirmed():
    section = whole(polly_pages.TAG_CONTROLS)
    for view in (
        "meta.tag_instances",
        "meta.tag_citations",
        "meta.section_tags",
        "meta.policy_coverage",
        "meta.library_documents",
    ):
        assert view in section, view
    for tool in ("assign_tag", "unassign_tag", "cite_tag_assignment", "cite_tag_definition"):
        assert tool in section, tool
    assert "confirm" in section
    assert section in chat._SYSTEM
    assert "REQ-" not in section


def test_the_screen_state_publishes_the_tags_shape_she_is_told_of():
    for key in ("kind", "key", "control", "via", "citationGap", "needsReview", "expired"):
        assert f"{key}" in SCREEN, key
        assert key in polly_pages.TAG_CONTROLS, key
    assert "useScreenTags(" in (UI / "components/TagControl.tsx").read_text()
    tool = next(t for t in chat._CLIENT_TOOLS if t["name"] == "read_screen")
    assert "`tags`" in tool["description"]


def test_she_can_read_the_mcp_explorer():
    """The MCP explorer was described as her own chat, and published nothing to read_screen."""
    explore = polly_pages.PAGES["/explore"]
    assert "MCP explorer" in explore.what
    assert "separate chat" in explore.what
    assert "same chat" not in explore.what
    assert "state.mcpQuestion" in explore.sets
    assert "/sql with it as state.sql" in explore.what
    assert "/python" in explore.what and "state.code" in explore.what
    assert {"status", "error", "draft", "tools", "messageCount", "messages"} <= _reads("/explore")
    assert "/explore" in _published("INPUT_ROUTES")
    assert "this same chat" not in chat._SYSTEM
    assert "this same chat" not in json.dumps(chat._CLIENT_TOOLS)


def test_the_mcp_explorer_publishes_what_the_table_names():
    page = (ROOT / "provisa-ui/src/pages/McpExplorePage.tsx").read_text()
    assert 'useScreenInputs("/explore"' in page
    assert "mcpQuestion?: string" in page


# -- REQ-2281 (amended 2026-12-03): every control and state of the Entities page and the Ontology
# term panel's Make an entity and Open entity is named in its page's row ------------------------

_ENTITY_UI = ROOT / "provisa-ui/src"
_ENTITY_PAGES = {
    "/context/entities": (
        "pages/context/EntitiesPage.tsx",
        "pages/context/EntityPanel.tsx",
        "pages/context/EntityEditForm.tsx",
        "pages/context/EntityTextScan.tsx",
        "pages/context/EntityAliasReview.tsx",
        "components/entities/EntityInstanceGraph.tsx",
    ),
    "/context/ontology": ("components/admin/TermEntityAction.tsx",),
}
# GroundingRolesFields draws its rows under the prefix each page gives it.
_ROLE_FIELDS = "components/entities/GroundingRolesFields.tsx"
_ROLE_PREFIXES = {"/context/entities": "entity-edit", "/context/ontology": "term-entity"}
_TEST_ID = re.compile(
    r'(?:data-testid|testId)=(?:"([^"]+)"|\{`([^`]+)`\})|"data-testid": "([^"]+)"'
)


def _entity_test_ids(text: str, prefix: str | None = None) -> set[str]:
    """Each test id a file names: a literal whole, a template up to its first substitution."""
    ids: set[str] = set()
    for literal, template, submit in _TEST_ID.findall(text):
        if template:
            if prefix is not None:
                template = template.replace("${testPrefix}", prefix)
            ids.add(template.split("${", 1)[0])
        else:
            ids.add(literal or submit)
    return ids


def _entity_page_ids(route: str) -> set[str]:
    ids: set[str] = set()
    for file in _ENTITY_PAGES[route]:
        ids |= _entity_test_ids((_ENTITY_UI / file).read_text())
    return ids | _entity_test_ids((_ENTITY_UI / _ROLE_FIELDS).read_text(), _ROLE_PREFIXES[route])


@pytest.mark.parametrize("route", sorted(_ENTITY_PAGES))
def test_every_entity_control_is_named_in_its_pages_row(route):
    row = polly_pages.PAGES[route]
    text = f"{row.what} {row.sets} {row.reads}"
    missing = sorted(i for i in _entity_page_ids(route) if i not in text)
    assert missing == [], f"{route} row does not name {missing}"


def test_she_is_told_a_source_credential_is_a_secret_reference():
    # api/source_commands.py: register_source/update_source take secrets, a JSON object of each
    # secret field's reference (${secret:NAME} or ${env:NAME}); a secret in settings is refused.
    from provisa.api import source_commands

    page = polly_pages.PAGES["/commands"].what
    assert source_commands._REFERENCE_FORM.strip('"') in page
    assert "secrets argument is a JSON object giving each secret field" in page
    assert "a secret field given in settings is refused" in page
    assert "as an organization secret, never given as a value" not in page


# -- REQ-2465: how an agent is built, told to who may define one -------------------------------

_AGENT_UI = "\n".join(
    (UI / f).read_text()
    for f in (
        "pages/CommandsPage.tsx",
        "pages/AgentsPage.tsx",
        "pages/agents/AgentCommands.tsx",
        "pages/agents/AgentFields.tsx",
        "pages/agents/StepsFields.tsx",
        "pages/agents/StepEditor.tsx",
        "pages/agents/PageFields.tsx",
        "pages/agents/LiveView.tsx",
    )
)
# The test ids she is told that the screens write as they are.
_AGENT_IDS = (
    "agents-new",
    "commands-toggle-form",
    "commands-agents-list",
    "command-type",
    "command-duplicate-agent",
    "agent-edit",
    "agent-name",
    "agent-domain",
    "agent-purpose",
    "agent-chat-page",
    "agent-opening-message",
    "agent-suggested-questions",
    "agent-sites",
    "agent-add-step",
    "agent-instructions",
    "agent-update-when",
    "agent-add-skill",
    "agent-add-result",
    "agent-add-ask-value",
    "agent-add-setting",
    "agent-views",
    "agent-start-layout",
    "agent-add-block",
    "agent-live-view",
    "agent-live-waiting",
    "agent-live-refused",
    "agent-save",
)
# Those built from a name or a place: as she is told each, and as the code builds it.
_AGENT_BUILT_IDS = {
    "agent-section-<section>": "agent-section-${section}",
    "agent-step-<n>-name": "agent-step-${at}-name",
    "agent-step-<n>-sql": "agent-step-${at}-sql",
    "agent-step-<n>-command": "agent-step-${at}-command",
    "agent-step-<n>-text": "agent-step-${at}-text",
    "agent-step-<n>-gives": "agent-step-${at}-gives",
    "agent-add-step-query": "agent-add-step-${kind}",
    "command-delete-agent-<name>": "command-delete-agent-${agent.name}",
    "agent-<name>-edit": "${testId}-edit",
    "agent-ask_your_data-copy": "${testId}-copy",
}


def _told(*rights: str) -> str:
    """The system prompt of a person who holds ``rights`` alone."""
    from provisa.api.mcp import tool_groups
    from provisa.api.mcp.polly_person import Person

    person = Person(
        roles=(("one", ""),),
        rights=frozenset(rights),
        reach=(),
        queries=frozenset(),
        mutations=frozenset(),
        routes=frozenset({("PUT", "/admin/agent-definitions/{name}")}),
    )
    assert tool_groups.offered_to_polly("admin_request", person.rights, person.kinds())
    return chat._system_prompt(None, person=person, tools=chat._tools_for(person, hosted=False))


def test_how_an_agent_is_built_is_told_only_to_who_may_define_one():
    told, untold = _told("agent_rw"), _told("table_registration", "query_development")
    for words in (
        *_AGENT_IDS,
        *_AGENT_BUILT_IDS,
        "command=agent:<name>",
        "POST /admin/agent-definitions/<name>/page",
        "PUT /admin/agent-definitions/<name>",
    ):
        assert words in told, words
        assert words not in untold, words
    assert "\n- /commands: " in untold and "\n- /agents: " in untold


@pytest.mark.parametrize("test_id", _AGENT_IDS)
def test_the_agent_controls_named_are_on_the_screens(test_id):
    assert f'"{test_id}"' in _AGENT_UI


@pytest.mark.parametrize("built", sorted(set(_AGENT_BUILT_IDS.values())))
def test_the_agent_controls_built_from_a_name_are_on_the_screens(built):
    assert f"`{built}`" in _AGENT_UI


def test_the_tabs_of_an_agent_are_named_with_their_labels():
    draft = (UI / "pages/agents/agentDraft.ts").read_text()
    sections = re.search(r"AGENT_SECTIONS = \[(.*?)\]", draft)
    assert sections is not None
    words = json.loads((UI / "i18n/locales/en/agents.json").read_text())["agents"]
    row = polly_pages.PAGES["/commands"]
    for section in re.findall(r'"(\w+)"', sections.group(1)):
        assert f"agent-section-{section} ({words[f'section_{section}']})" in row.what
        assert section in row.sets
    for label in ("roles", "otherDomains", "commands"):  # the pickers with no test id
        assert words[label] in row.what, label
    assert words["remove"].replace("{{what}}", "answer") in row.what


def test_an_agents_panel_is_at_the_address_she_is_told():
    detail = (UI / "components/list/useDetailParam.ts").read_text()
    assert 'agent: "agent:"' in detail
    dialog = (UI / "components/list/PanelDelete.tsx").read_text()
    assert "`${testId}-confirm-dialog`" in dialog
    assert "`${testId}-confirm`" in (UI / "components/ConfirmDialog.tsx").read_text()
