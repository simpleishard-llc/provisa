# Generated from docs/arch/requirements.yaml. Do not hand-edit.
Feature: REQ-577 — Cypher Query Frontend (Phase AU)
  # [SUPERSEDED by REQ-577 amendment, 2026-12-30 -- the shortest path in the data is given. Kept here for history; do not im…

  Scenario: REQ-577 default behaviour
    Given two routes of equal hop count that both join the same pair of nodes

    When shortestPath is asked, one row is answered for the pair

    And when allShortestPaths is asked, one row is answered for each of the two
