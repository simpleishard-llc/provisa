// Copyright (c) 2026 Kenneth Stott
// Canary: 9dac97ff-d0e9-4b7e-b682-342da903dddd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Entities map (EntityMap, a canvas jsdom cannot draw) as a page's test stands it in: what it is
// opened on, and a click on it picking the entity "company".

export const EntityMap = ({
  focus,
  onEntity,
}: {
  focus: string | null;
  onEntity: (name: string) => void;
}) => (
  <button data-testid="entity-map-stub" onClick={() => onEntity("company")}>
    {focus ?? "every entity"}
  </button>
);

/** A reader whose graph serves no hub: the map with no record search above it. */
export const fetchHubGraph = async () => ({ hubs: [], edges: [] });
