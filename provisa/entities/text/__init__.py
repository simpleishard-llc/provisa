# Copyright (c) 2026 Kenneth Stott
# Canary: ab592092-e15c-4051-8867-3a7ecc2d3c9c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 Entities found in text: sales notes link to the products they mention, and a policy
links to the tables it governs.

* :mod:`.scope` -- what is searched: the columns a ``natural_language`` tag names.
* :mod:`.patterns` -- the pattern list, rebuilt each cycle: entity values and aliases, glossary
  term names and synonyms, and the registered table and column names.
* :mod:`.matcher` -- spaCy phrase matching (EntityRuler) with token boundaries, and the statistical
  model's entity types.
* :mod:`.ner` -- the org setting that maps each statistical type to an entity and a handling.
* :mod:`.mentions` -- row-level mentions as rows of the source domain's link table.
* :mod:`.found` -- the values the model added or offered, and the found ontology edges.
* :mod:`.scanner` -- the rotating scanner: budget, fingerprints, content-keyed reuse, status.
* :mod:`.governance` -- who sees a text link and a schema mention.
"""
