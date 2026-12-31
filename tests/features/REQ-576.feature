# Generated from docs/arch/requirements.yaml. Do not hand-edit.
Feature: REQ-576 — Cypher Query Frontend (Phase AU)
  # [SUPERSEDED by REQ-576 amendment, 2026-12-30 -- the shortest path in the data is given. Kept here for history; do not im…

  Scenario: REQ-576 default behaviour
    Given two labels joined by a two-hop route and by a three-hop route, and a pair of nodes joined only by the longer one

    When shortestPath is asked between the two labels

    Then that pair is answered with its three-hop path, and a pair joined by both with its two-hop path
