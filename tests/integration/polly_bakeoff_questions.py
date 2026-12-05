# Copyright (c) 2026 Kenneth Stott
# Canary: 6a1f3c84-9d27-4b50-8e16-2c7b9a4d0f53
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Polly bake-off's questions, each with the SQL whose rows are its right answers (REQ-2012).

Each named demo has its own questions (QUESTIONS, by demo name), asked on that demo and graded
over its tables: the weblogs demo's by tests/integration/test_polly_bakeoff_e2e.py. A demo's tour
may ask Polly any of its own (tests/unit/test_named_demo_tour.py), and every grading query names
its demo's tables and views as they register (tests/unit/test_polly_bakeoff_questions.py)."""

# Requirements: REQ-2012, REQ-2107, REQ-2053

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Question:
    text: str
    # The SQL whose rows are the right answers: a reply is right when it names any of them (a tie
    # for "the most" makes each tied value right).
    answer_sql: str


# The weblogs demo's own question, the one its tour answers in SQL and over REST.
DEMO_QUESTION = "Which pages are slowest, and which SQL makes them slow?"

WEBLOGS = (
    Question(
        "How many customers does the shop have?", 'SELECT COUNT(*) AS a FROM "shop"."customers"'
    ),
    Question("How many orders have been placed?", 'SELECT COUNT(*) AS a FROM "shop"."orders"'),
    Question(
        "How many requests are in the web access log?",
        'SELECT COUNT(*) AS a FROM "shop"."access_log"',
    ),
    Question(
        "How many requests were answered with a server error (a 5xx status)?",
        'SELECT COUNT(*) AS a FROM "shop"."access_log" WHERE status >= 500',
    ),
    Question(
        "Which product category has the most products?",
        'SELECT category AS a FROM "shop"."products" GROUP BY category '
        'HAVING COUNT(*) = (SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM "shop"."products" '
        "GROUP BY category) AS c)",
    ),
    Question(
        "What is the name of the most expensive product?",
        'SELECT name AS a FROM "shop"."products" '
        'WHERE price = (SELECT MAX(price) FROM "shop"."products")',
    ),
    Question(
        "Which city has the most customers?",
        'SELECT city AS a FROM "shop"."customers" GROUP BY city '
        'HAVING COUNT(*) = (SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM "shop"."customers" '
        "GROUP BY city) AS c)",
    ),
    Question(
        "Which page path was requested most often?",
        'SELECT path AS a FROM "shop"."access_log" GROUP BY path '
        'HAVING COUNT(*) = (SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM "shop"."access_log" '
        "GROUP BY path) AS c)",
    ),
    Question(
        "How many distinct customers have placed at least one order?",
        'SELECT COUNT(DISTINCT customer_id) AS a FROM "shop"."orders"',
    ),
    Question(
        "Which database table did the shop's SQL statements touch most often?",
        'SELECT table_name AS a FROM "shop"."view_slow_statements_by_table" WHERE statements = '
        '(SELECT MAX(statements) FROM "shop"."view_slow_statements_by_table")',
    ),
    # The demo's own question: right when the reply names the slowest page, on average.
    Question(
        DEMO_QUESTION,
        'SELECT path AS a FROM "shop"."view_slowest_pages" GROUP BY path '
        "ORDER BY AVG(page_ms) DESC LIMIT 1",
    ),
)

# The insider demo's post-review questions (REQ-2056): why the top case was flagged, who was over
# the wall for its deal, and what the customer-data sender read before sending.
_TOP_DEAL_CASE = (
    'SELECT deal_id FROM "bank"."view_review_queue" WHERE deal_id IS NOT NULL '
    "ORDER BY score DESC LIMIT 1"
)
INSIDER = (
    Question(
        "Who sent the highest-scoring deal message in the review queue, and which company is it "
        "about?",
        'SELECT sender AS a FROM "bank"."view_review_queue" WHERE deal_id IS NOT NULL AND score = '
        '(SELECT MAX(score) FROM "bank"."view_review_queue" WHERE deal_id IS NOT NULL)',
    ),
    Question(
        "Who was brought over the wall for the deal behind the highest-scoring deal message in "
        "the review queue?",
        'SELECT e.name AS a FROM "bank"."deal_team" AS t JOIN "bank"."employee" AS e '
        f"ON e.employee_id = t.employee_id WHERE t.deal_id = ({_TOP_DEAL_CASE})",
    ),
    Question(
        "How many customer records did the sender of the highest-scoring customer-data message "
        "read in the week before sending it?",
        'SELECT SUM(a.records_read) AS a FROM "bank"."customer_access" AS a '
        'JOIN "bank"."employee" AS e ON e.employee_id = a.employee_id '
        'JOIN "bank"."messages" AS m ON m.from_address = e.email '
        'WHERE m.id = (SELECT message_id FROM "bank"."view_review_queue" '
        "WHERE deal_id IS NULL ORDER BY score DESC LIMIT 1) "
        "AND a.accessed_at BETWEEN m.sent_at - INTERVAL '7 days' AND m.sent_at",
    ),
)

# The banking demo's question (REQ-2107): the agent reads the same end-of-day totals the dashboard
# and BI read, and names the branch the dashboard's and BI's numbers name.
_OCT_1 = "DATE '2026-10-01'"
BANKING = (
    Question(
        "Which branch had the largest net outflow on 1 October 2026?",
        'SELECT branch AS a FROM "banking"."view_eod_totals" '
        f"WHERE business_date = {_OCT_1} AND net_movement = "
        '(SELECT MIN(net_movement) FROM "banking"."view_eod_totals" '
        f"WHERE business_date = {_OCT_1})",
    ),
)

# The cloudpolicy demo's questions: the security lead's review of the disk-encryption policy.
CLOUDPOLICY = (
    Question(
        "Which attached disks break the policy's disk encryption control, and which section "
        "requires it?",
        'SELECT resource_name AS a FROM "cloudpolicy"."view_cmek_violations" '
        "UNION ALL SELECT '4.2'",
    ),
    Question(
        "Which disks without a customer-managed key are covered by an exception that is still "
        "in date?",
        'SELECT resource_name AS a FROM "cloudpolicy"."view_daily_review" '
        "WHERE status = 'covered by an exception'",
    ),
    Question(
        "Which incidents cite a policy section other than the control they are about?",
        'SELECT number AS a FROM "cloudpolicy"."view_incident_controls" '
        "WHERE finding <> 'cites its control'",
    ),
    Question(
        "Which controls of the policy does no check enforce?",
        'SELECT section AS a FROM "cloudpolicy"."view_unchecked_controls"',
    ),
    Question(
        "Which incidents name a disk the cloud inventory does not have?",
        'SELECT i.number AS a FROM "cloudpolicy"."incident" AS i '
        'LEFT JOIN "cloudpolicy"."storage_resources" AS d ON d.resource_name = i.cmdb_ci__display '
        "WHERE d.resource_name IS NULL",
    ),
)

# The audit demo's questions (REQ-2040): the analyst's series on one client's Single Audit
# readiness, its schedule set beside its federal award records.
_BRINDLEWOOD = "'Brindlewood Community Health'"
_OPEN_ITEMS = "('timing', 'missing', 'unrecorded')"
AUDIT = (
    Question(
        "Which federal awards does Brindlewood Community Health's 2023 schedule record?",
        'SELECT s.aln AS a FROM "audit"."grant_schedule" AS s '
        'JOIN "audit"."clients" AS c ON c.client_id = s.client_id '
        f"WHERE c.client_name = {_BRINDLEWOOD}",
    ),
    Question(
        "What do Brindlewood Community Health's federal award records show obligated to it in "
        "federal fiscal 2023?",
        'SELECT n.aln AS a FROM "audit"."award_notices" AS n '
        'JOIN "audit"."clients" AS c ON c.client_id = n.client_id '
        f"WHERE c.client_name = {_BRINDLEWOOD} AND n.action_fiscal_year = 2023",
    ),
    Question(
        "Where do Brindlewood Community Health's schedule and its federal award records differ?",
        'SELECT aln AS a FROM "audit"."view_readiness" '
        f"WHERE client_name = {_BRINDLEWOOD} AND finding IN {_OPEN_ITEMS}",
    ),
    Question(
        "Which of Brindlewood Community Health's differences are timing differences, and which "
        "are missing awards?",
        'SELECT aln AS a FROM "audit"."view_readiness" '
        f"WHERE client_name = {_BRINDLEWOOD} AND finding IN ('timing', 'missing')",
    ),
    Question(
        "What goes in Brindlewood Community Health's readiness memo?",
        'SELECT aln AS a FROM "audit"."view_readiness" '
        f"WHERE client_name = {_BRINDLEWOOD} AND finding IN {_OPEN_ITEMS}",
    ),
)

# The banksecrecy demo's question (REQ-2201): the concept asked in plain words, answered from the
# governed view the tour reads in SQL and GraphQL: each person with cash that needs a report.
BANKSECRECY = (
    Question(
        "Which cash needs a currency transaction report?",
        'SELECT person AS a FROM "banksecrecy"."view_ctr_required"',
    ),
    # Answered from the reference library by graph retrieval (REQ-2185): the passages of 31 CFR
    # 1010.314 and 1020.320 name the suspicious activity report. The right answer is that report,
    # asked of a bank that has someone structuring (the view has rows).
    Question(
        "A customer keeps depositing cash just under $10,000; what must the bank do?",
        'SELECT DISTINCT \'suspicious activity report\' AS a FROM "banksecrecy"."view_structuring"',
    ),
)

# The testdata demo's question (REQ-2053): the assistant reads customers.email's latest profile run
# and proposes its fake (propose_fakes, the column named though it declares one already). The
# profile shows email addresses, so the right answer is the email fake, not a value of the table.
TESTDATA = (
    Question(
        "Which fake would you propose for customers.email from its latest profile?",
        "SELECT 'email()' AS a",
    ),
)

# The affirmation demo's questions (REQ-2006), which its tour asks Polly: over the break queue, the
# break least time from its cutoff (EU breaks tie) and the one a failed settlement costs most a day.
AFFIRMATION = (
    Question(
        "Which trade break has the least time left before its market's affirmation cutoff?",
        'SELECT trade_ref AS a FROM "postrade"."view_break_queue" WHERE minutes_to_cutoff = '
        '(SELECT MIN(minutes_to_cutoff) FROM "postrade"."view_break_queue")',
    ),
    Question(
        "Which trade break would accrue the largest penalty a day if it failed to settle?",
        'SELECT trade_ref AS a FROM "postrade"."view_break_queue" WHERE penalty_per_day = '
        '(SELECT MAX(penalty_per_day) FROM "postrade"."view_break_queue")',
    ),
    Question(
        "How many of today's allocations were affirmed?",
        'SELECT COUNT(*) AS a FROM "postrade"."affirmation_log"',
    ),
)

# The gleif demo's questions (REQ-2379): GLEIF's ownership graph, read live from AskAmerica. A
# corporate family is an ultimate parent and the entities that report it as the top of their group.
_HSBC_HOLDINGS = "'MLU0ZO3ML4LN2LL2TL39'"
_HSBC_BANK_USA = "'1IE8VN30JCEQV1H4R804'"
_ULTIMATE = "'IS_ULTIMATELY_CONSOLIDATED_BY'"
GLEIF = (
    Question(
        "How many legal entities does GLEIF register, and how many corporate families are there?",
        'SELECT COUNT(*) AS a FROM "gleif"."legal_entities"',
    ),
    Question(
        "Which ultimate parents have the most subsidiaries?",
        'SELECT parent_legal_name AS a FROM "gleif"."view_families" '
        'WHERE subsidiaries = (SELECT MAX(subsidiaries) FROM "gleif"."view_families")',
    ),
    Question(
        "Draw HSBC Holdings plc's ownership tree.",
        'SELECT child_legal_name AS a FROM "gleif"."parents" '
        f"WHERE parent_lei = {_HSBC_HOLDINGS} AND relationship_type = 'IS_DIRECTLY_CONSOLIDATED_BY'",
    ),
    Question(
        "Which entities share an ultimate parent with HSBC Bank USA?",
        'SELECT p.parent_legal_name AS a FROM "gleif"."parents" AS p '
        f"WHERE p.child_lei = {_HSBC_BANK_USA} AND p.relationship_type = {_ULTIMATE}",
    ),
)

# Each named demo's questions, by its name (its directory under demo/named).
QUESTIONS: dict[str, tuple[Question, ...]] = {
    "weblogs": WEBLOGS,
    "insider": INSIDER,
    "banking": BANKING,
    "cloudpolicy": CLOUDPOLICY,
    "audit": AUDIT,
    "banksecrecy": BANKSECRECY,
    "testdata": TESTDATA,
    "affirmation": AFFIRMATION,
    "gleif": GLEIF,
}
