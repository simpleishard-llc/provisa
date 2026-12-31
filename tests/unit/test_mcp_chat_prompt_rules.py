# Copyright (c) 2026 Kenneth Stott
# Canary: 83da44a8-1f6a-4e87-a309-c65fe0e9cb1f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1832 / REQ-1834 / REQ-1846: the rules Polly's system prompt and navigate tool carry."""

from __future__ import annotations

from provisa.api.mcp import chat as chat_mod


def _flat(text: str) -> str:
    return " ".join(text.split())


def _navigate_tool() -> dict:
    return next(t for t in chat_mod._CLIENT_TOOLS if t["name"] == "navigate")


class TestSingleConfirmation:  # REQ-1832, REQ-2114
    def test_a_single_candidate_is_proposed_with_no_prior_permission_question(self):
        s = _flat(chat_mod._SYSTEM)
        assert "If exactly one candidate was found, propose it with admin_mutation right away" in s
        assert "never ask a separate 'shall I?' question first" in s

    def test_a_multi_candidate_pick_comes_before_any_proposal(self):
        s = _flat(chat_mod._SYSTEM)
        assert "Then propose that ONE chosen candidate with admin_mutation" in s
        assert (
            "Never propose a candidate from a multi-candidate result the user has not picked" in s
        )

    def test_the_one_confirmation_is_the_change_shown_in_the_chat(self):
        """REQ-2114: admin_mutation itself shows the change and waits for the user's yes."""
        s = _flat(chat_mod._SYSTEM)
        assert (
            "admin_mutation itself shows the user the change and waits for them to confirm it" in s
        )
        assert "sends it from their own session only when they confirm there" in s

    def test_an_outcome_message_and_a_next_step_follow_the_action(self):
        s = _flat(chat_mod._SYSTEM)
        assert "never end the turn silently right after a tool call" in s
        assert "suggest the natural next step" in s


class TestTheAdminApi:  # REQ-2114
    def test_every_change_is_an_admin_mutation_as_the_user(self):
        s = _flat(chat_mod._SYSTEM)
        assert "you act as the user through the same admin API the UI calls" in s
        assert "Make every change with admin_mutation" in s
        assert "exactly as on the admin page" in s

    def test_a_refused_change_is_put_right_and_never_proposed_as_it_was(self):
        """REQ-2114 (amended 2026-12-31), issue 468."""
        s = _flat(chat_mod._SYSTEM)
        assert "Select success, message and code in every mutation" in s
        assert "propose the corrected change with admin_mutation, without asking whether to" in s
        assert "Never propose the same change again as it was refused" in s
        assert "say once what was refused and why, and stop" in s
        assert "report its answer as it came" not in s

    def test_a_relationships_tables_are_given_by_name_or_id(self):
        s = _flat(chat_mod._SYSTEM)
        assert "sourceTableId, targetTableId and viaTable (each a registered table's name or" in s

    def test_rest_actions_and_relationship_discovery_are_reached(self):
        s = _flat(chat_mod._SYSTEM)
        assert "found with admin_rest_routes and reached with admin_request" in s
        assert "run discover_relationships for it" in s
        assert "/admin/discover/candidates/{id}/accept" in s

    def test_the_discovery_tool_names_every_key_it_returns(self):
        """REQ-413: discover_relationships is a stored run; its description states what the
        answer holds (provisa.api.mcp.admin_api.discover_relationships)."""
        tool = next(t for t in chat_mod._TOOLS if t["name"] == "discover_relationships")
        described = _flat(tool["description"])
        for key in ("candidates", "foreign_keys", "semantics", "run_id", "proposals"):
            assert key in described, key
        assert "stored run" in described

    def test_show_demo_or_teach_uses_the_screen_not_the_api(self):
        """REQ-2115's rule stands."""
        s = _flat(chat_mod._SYSTEM)
        assert "shown, demoed or taught how something is done, use the screen instead" in s

    def test_the_per_action_source_and_table_tools_are_gone(self):
        names = {t["name"] for t in chat_mod._TOOLS} | set(chat_mod._CLIENT_TOOL_NAMES)
        assert not names & {
            "propose_source",
            "propose_table",
            "create_source_now",
            "register_table_now",
        }
        assert {"admin_schema", "admin_query", "admin_rest_routes", "discover_relationships"} <= {
            t["name"] for t in chat_mod._TOOLS
        }
        assert {"admin_mutation", "admin_request"} <= set(chat_mod._CLIENT_TOOL_NAMES)


class TestTheProductDocs:  # REQ-2114
    def test_polly_has_both_docs_tools_as_server_tools(self):
        tools = {t["name"]: t for t in chat_mod._TOOLS}
        assert tools["search_docs"]["input_schema"]["required"] == ["query", "language"]
        assert tools["read_doc"]["input_schema"]["required"] == ["address", "language"]
        assert not {"search_docs", "read_doc"} & set(chat_mod._CLIENT_TOOL_NAMES)

    def test_product_questions_are_answered_from_the_docs_she_read(self):
        s = _flat(chat_mod._SYSTEM)
        assert "is answered from the product documentation, which you read yourself" in s
        assert "call search_docs in the user's language, then read_doc" in s
        assert "cite each section by its title and address" in s

    def test_she_never_asks_for_the_docs_and_never_guesses_their_syntax(self):
        s = _flat(chat_mod._SYSTEM)
        assert "Never tell the user to read the docs and paste them to you" in s
        assert "never say you cannot read the docs" in s
        assert "never guess a syntax, a tag or a type the docs state" in s

    def test_the_prompt_names_the_per_language_code_references(self):
        s = _flat(chat_mod._SYSTEM)
        assert "code-sources#python-reference" in s
        for section in ("#node-reference", "#go-reference", "#rust-reference"):
            assert section in s, section

    async def test_the_dispatch_reads_the_shipped_docs_site(self, monkeypatch):
        calls = []

        def search(query, language):
            calls.append(("search", query, language))
            return {"results": []}

        def read(address, language):
            calls.append(("read", address, language))
            return {"text": ""}

        monkeypatch.setattr(chat_mod.docs_tools, "search_docs", search)
        monkeypatch.setattr(chat_mod.docs_tools, "read_doc", read)
        await chat_mod._dispatch_tool(
            None, "r", "search_docs", {"query": "@table", "language": "fr"}, scope=None
        )
        await chat_mod._dispatch_tool(
            None, "r", "read_doc", {"address": "code-sources#writes", "language": "en"}, scope=None
        )
        assert calls == [
            ("search", "@table", "fr"),
            ("read", "code-sources#writes", "en"),
        ]


class TestReadScreen:  # REQ-2115
    def test_read_screen_is_a_client_tool_taking_no_input(self):
        tool = next(t for t in chat_mod._CLIENT_TOOLS if t["name"] == "read_screen")
        assert tool["input_schema"] == {"type": "object", "properties": {}}
        assert "read_screen" in chat_mod._CLIENT_TOOL_NAMES

    def test_the_prompt_reads_the_screen_when_the_user_points_at_it(self):
        s = _flat(chat_mod._SYSTEM)
        assert "call read_screen first and work from what it returns" in s
        assert "never say you cannot see the screen" in s


class TestNavigateBeforeAction:  # REQ-1834
    def test_the_prompt_requires_navigating_to_the_page_first_every_time(self):
        s = _flat(chat_mod._SYSTEM)
        assert "call navigate to that page FIRST" in s
        assert "Do this every single time that kind of action comes up" in s
        assert "even when the action's own tool doesn't require the user to be on that page" in s


class TestNavigateRouteCatalogAndState:  # REQ-1846
    def test_the_description_names_the_real_graphql_route_and_forbids_the_wrong_guesses(self):
        d = _flat(_navigate_tool()["description"])
        assert "/query (GraphQL)" in d
        assert "NOT /explore" in d
        assert "NOT /admin/explorer" in d

    def test_the_tool_accepts_an_optional_state_object(self):
        schema = _navigate_tool()["input_schema"]
        assert schema["properties"]["state"]["type"] == "object"
        assert schema["required"] == ["route"]
        assert "autoRun" in schema["properties"]["state"]["description"]

    def test_state_reaches_the_browser_unchanged_for_a_graphql_query(self):
        call = {
            "id": "t1",
            "name": "navigate",
            "input": {
                "route": "/query",
                "state": {"query": "query Q { iris { id } }", "autoRun": True},
            },
        }
        prepared, note = chat_mod._prepare_client_call(call)
        assert prepared == call
        assert note is None


class TestClaimsAndFailures:
    """From a maintainer's transcript on the sonnets demo."""

    def test_nothing_is_claimed_done_beside_the_call_that_does_it(self):
        # "Done -- the Cypher explorer (/graph) is now running this...", written with the navigate.
        s = _flat(chat_mod._SYSTEM)
        assert (
            "Text you write in the same message as a tool call is written before that call's result exists"
            in s
        )
        assert "never say there that anything is done, open, running, shown or fixed" in s

    def test_a_failure_is_explained_only_from_its_error(self):
        # A binder error on _nf_query was blamed on "an active natural-language / vector search ...
        # stuck on the Graph page's state", and the user told to clear a search box there is none of.
        s = _flat(chat_mod._SYSTEM)
        assert "Explain a failure only from its error text and the tool results" in s
        assert "never invent a cause, a mechanism, or UI state" in s
        assert "never tell the user to change something you have not seen" in s

    def test_a_provisa_error_is_said_quoted_and_worked_around(self):
        s = _flat(chat_mod._SYSTEM)
        assert "'Binder Error', an internal column such as _nf_query) -- is a Provisa error" in s
        assert "say so, quote it, and offer a working way to the same answer" in s
        assert "never a step for the user to fix it" in s

    def test_a_picture_and_a_graph_page_view_are_both_done_not_offered(self):
        # "collapse by theme ... or render it as a picture here in the chat?"
        s = _flat(chat_mod._SYSTEM)
        assert "Never offer a choice between a picture in the chat and the Graph page" in s
        assert "do both in the same turn: render_graph, and navigate to /graph" in s

    def test_a_choice_carries_all_the_user_needs_in_its_question(self):
        # Text beside the present_choice call is not shown, so the widget's question is all there is.
        s = _flat(chat_mod._SYSTEM)
        assert "`question` is all the user sees beside the options" in s
        assert "the user never sees it" in s


def test_a_failed_catalog_search_is_followed_by_browsing_the_catalog():
    # On the bake-off's server (no embedding model), GPT-5.4 mini's search_catalog failed on every
    # question and it answered "I couldn't search the catalog" eleven times instead of listing
    # the tables, which the other models did.
    s = _flat(chat_mod._SYSTEM)
    assert "A search that fails (no embedding model is enabled, say) is no answer either" in s
    assert "find the data with list_schemas, list_tables and describe_table instead" in s


def test_a_page_is_opened_besides_the_answer_not_instead():
    # GPT-5.4 mini opened the SQL page and said the top city was "the one returned by the SQL query
    # at the top of the results" (bake-off run 38635124027).
    s = _flat(chat_mod._SYSTEM)
    assert (
        "Answer in the chat: opening a page is in addition to the answer, never instead of it" in s
    )


class TestOneFileOrMany:  # REQ-2113
    def test_one_file_is_a_csv_or_parquet_source_given_its_file_by_download(self):
        s = _flat(chat_mod._SYSTEM)
        assert "ONE file by a fully resolved path" in s
        assert "download_from set to that path" in s
        assert "register_table_from_file true" in s
        assert "refuses a file mount path by name: offer an https:// or s3:// address" in s

    def test_a_directory_a_glob_or_several_files_is_a_files_source(self):
        s = _flat(chat_mod._SYSTEM)
        assert "A directory, a glob or several files is a files source instead (type='files'" in s

    def test_the_create_source_input_carries_the_download_fields(self):
        """REQ-2114: what the old proposal tool described now guides the createSource input."""
        s = _flat(chat_mod._SYSTEM)
        assert "sets download_from and leaves path out" in s
        assert "register_table_from_file with table_domain_id" in s


class TestExploreSurfaces:
    """Polly's Explore surfaces: every one named with its state key, and what gRPC carries."""

    def test_sparql_is_a_surface_with_its_state_key(self):
        system = _flat(chat_mod._SYSTEM)
        assert "NINE query surfaces" in system
        assert "SPARQL /sparql (state.query)" in system
        tool = _flat(_navigate_tool()["description"])
        assert "/sparql (SPARQL)" in tool
        state = _flat(_navigate_tool()["input_schema"]["properties"]["state"]["description"])
        assert '/sparql -> {"query": "SELECT ..."}' in state

    def test_sparql_says_where_its_vocabulary_comes_from(self):
        assert "admin_request GET /data/sparql/vocabulary" in _flat(chat_mod._SYSTEM)

    def test_a_grpc_request_body_can_be_handed_over(self):
        system = _flat(chat_mod._SYSTEM)
        state = _navigate_tool()["input_schema"]["properties"]["state"]["description"]
        assert "gRPC /grpc (state.grpcMethod, state.grpcBody)" in system
        assert "grpcBody" in state

    def test_grpc_read_mask_filter_limit_and_offset_are_taught(self):
        system = _flat(chat_mod._SYSTEM)
        assert 'read_mask {"paths": [...]} the fields to return' in system
        assert 'filter {"column": value} equality on columns only' in system
        assert "limit the row count (100 when absent)" in system
        assert "a row read does not apply it" in system

    def test_a_graphql_query_shown_in_grpc_carries_its_fields(self):
        system = _flat(chat_mod._SYSTEM)
        assert "A GraphQL query shown in gRPC carries its fields" in system
        assert "read_mask.paths set to the query's fields" in system
        assert "rather than dropping it silently" in system

    def test_jsonapi_and_openapi_urls_carry_fields_and_filters(self):
        system = _flat(chat_mod._SYSTEM)
        assert "add fields[<table>]=a,b" in system
        assert 'filter=[{"field":"col","comparator":"eq","value":"x"}]' in system
        assert "state.openApiBody" in system

    def test_read_screen_reports_the_inputs_of_a_page_with_no_editor(self):
        tool = next(t for t in chat_mod._CLIENT_TOOLS if t["name"] == "read_screen")
        text = _flat(tool["description"])
        assert "gRPC: method, body" in text
        assert "JSON:API: url, table, fields" in text
        assert "OpenAPI: operation, parameters, body" in text


class TestReadBack:
    def test_a_page_is_said_to_be_opened_only_from_what_the_screen_shows(self):
        system = _flat(chat_mod._SYSTEM)
        assert "A navigate with state reads the screen back before it answers" in system
        assert "never 'Done'" in system
        assert "Say a page was opened with something only from that result" in _flat(
            _navigate_tool()["description"]
        )


class TestGraphExplorersRunUnlessHeld:  # REQ-1159 (amended 2026-11-28)
    """Cypher and SPARQL run a handed query on open with no autoRun; a write or a query with
    placeholders to fill is held unrun. /sql and /query keep autoRun."""

    def test_the_navigate_description_tells_the_graph_explorers_rule(self):
        d = _flat(_navigate_tool()["description"])
        assert (
            "/graph and /sparql run what they are handed as soon as they open, with no autoRun" in d
        )
        assert '"write" for a statement that writes' in d
        assert '"parameters" for one that still carries placeholders the user must fill' in d
        assert "/sql and /query run it immediately when state.autoRun is true" in d

    def test_the_state_description_keeps_autorun_off_the_graph_explorers(self):
        d = _flat(_navigate_tool()["input_schema"]["properties"]["state"]["description"])
        assert 'On /sql and /query, also set "autoRun": true' in d
        assert "/graph and /sparql take no autoRun" in d
        assert "Always also set" not in d

    def test_the_system_prompt_tells_the_graph_explorers_rule(self):
        s = _flat(chat_mod._SYSTEM)
        assert "Cypher /graph and SPARQL /sparql run a handed query as soon as they open" in s
        assert 'state.hold="write"' in s
        assert 'state.hold="parameters"' in s
        assert "On /sql and /query pass state.autoRun=true" in s
        assert "Always pass state.autoRun=true" not in s


class TestRecommendedOptionsArriveSelected:
    # REQ-1816 (amended 2026-12-17): Polly said "Recommended: cash transaction (2), ..." in the
    # question and every checkbox was empty. Which options she recommends travels as data.

    @staticmethod
    def _present_choice() -> dict:
        return next(t for t in chat_mod._CLIENT_TOOLS if t["name"] == "present_choice")

    def test_the_tool_schema_carries_a_recommended_list_of_option_values(self):
        props = self._present_choice()["input_schema"]["properties"]
        assert props["recommended"]["type"] == "array"
        assert props["recommended"]["items"] == {"type": "string"}
        assert "recommended" not in self._present_choice()["input_schema"]["required"]
        assert "exactly as written in `options`" in _flat(props["recommended"]["description"])

    def test_the_prompt_tells_polly_to_fill_recommended_whenever_she_recommends(self):
        s = _flat(chat_mod._SYSTEM)
        assert "Whenever you recommend some of the options, list them in `recommended`" in s
        assert "they arrive already selected" in s


class TestEmojiSparingly:
    # REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): Polly uses emoji where they help, sparingly
    # and never in place of words, as her system prompt says.

    def test_the_prompt_says_emoji_help_sparingly_never_instead_of_words(self):
        s = _flat(chat_mod._SYSTEM)
        assert "Use emoji where they help the reader, sparingly" in s
        assert "never in place of words" in s


class TestAnEmojiIsAnAnswer:
    # REQ-1795 (amended 2026-12-19, AN EMOJI IS AN ANSWER): a prompt that is only an emoji is read
    # in light of Polly's last message: it answers her question when she asked one, and otherwise
    # it is the person's reaction; never a new search request.

    def test_the_rule_sits_beside_the_emoji_rule(self):
        s = _flat(chat_mod._SYSTEM)
        sparingly = s.index("Use emoji where they help the reader, sparingly")
        answer = s.index("A prompt that is only an emoji")
        assert 0 < answer - sparingly < 400

    def test_an_emoji_answers_her_last_question_and_she_acts_on_it(self):
        s = _flat(chat_mod._SYSTEM)
        assert (
            "A prompt that is only an emoji (or an emoji with a word or two) is read in light of "
            "your last message" in s
        )
        assert "When your last message asked a question, it answers it" in s
        # REQ-1795 (amended 2026-12-20, THE MEANINGS TABLE IS THE ONLY LIST): yes and no are read
        # from the reply emoji table alone; the rule names no emoji of its own.
        assert "it answers it by that emoji's meaning in the REPLY EMOJI table below" in s
        assert "a meaning that agrees or approves is yes, one that disagrees or cancels is no" in s
        assert "act on that answer at once" in s

    def test_ok_hand_is_no_longer_a_yes(self):
        # REQ-1795 (amended 2026-12-20): 👌 is outside the table, so it carries tone only.
        assert "👌" not in chat_mod._SYSTEM

    def test_otherwise_it_is_a_reaction_and_a_thumbs_down_gets_a_brief_question(self):
        s = _flat(chat_mod._SYSTEM)
        assert "Otherwise it is the person's reaction to your last answer" in s
        assert "after a thumbs down, ask briefly what was wrong" in s

    def test_it_is_never_a_redo_or_a_new_search(self):
        s = _flat(chat_mod._SYSTEM)
        assert "Never treat it as a new search request" in s
        assert "never redo the work or run a new search because of it" in s


class TestQueriesShownTagged:  # REQ-2433
    def test_every_query_shown_is_a_code_block_tagged_with_its_language(self):
        """REQ-2433: the panel offers a query's editor only for a block tagged with its language."""
        s = _flat(chat_mod._SYSTEM)
        assert "Show every query you write in a code block tagged with its language" in s
        for tag in ("```sql", "```graphql", "```cypher", "```sparql"):
            assert tag in s

    def test_a_reader_given_no_tool_is_still_told_to_tag_queries(self):
        """REQ-2246: the rule names no tool, so no reader's guidance leaves it out."""
        s = _flat(chat_mod._guide().within(frozenset()))
        assert "Show every query you write in a code block tagged with its language" in s


class TestComputedColumnsAndViews:  # REQ-2114, REQ-2378
    """Asked for a full name on a table, Polly said it needed a view, and that she had no tool to
    create one."""

    def test_a_value_of_one_row_is_a_computed_column_and_never_a_view(self):
        s = _flat(chat_mod._SYSTEM)
        assert "is a computed column of that table, never a reason for a view" in s
        assert "On a registered table, add one with updateTable" in s

    def test_a_view_is_created_with_register_table(self):
        s = _flat(chat_mod._SYSTEM)
        assert "are a view, created with registerTable: sourceId '__derived__'" in s

    def test_a_search_that_finds_nothing_is_no_missing_tool(self):
        assert "never say you have no tool for a change because one search found nothing" in _flat(
            chat_mod._SYSTEM
        )
