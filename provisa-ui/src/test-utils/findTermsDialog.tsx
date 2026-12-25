// Copyright (c) 2026 Kenneth Stott
// Canary: 7c0e5b93-2a4f-4d81-b6e3-1f9a8d5c2e40
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Find terms dialog as a test renders it alone: the scan it shows is held here, as the
// glossary holds it in the URL (REQ-2277 rule 4).

import { useState, type ComponentProps } from "react";
import { FindTermsDialog } from "../components/admin/FindTermsDialog";

type Props = Omit<ComponentProps<typeof FindTermsDialog>, "openScan" | "onOpenScan"> & {
  /** The scan the dialog opens on, as a link to its review gives it. */
  atScan?: number;
};

export function FindTermsHarness({ atScan, ...props }: Props) {
  const [openScan, setOpenScan] = useState<number | null>(atScan ?? null);
  return <FindTermsDialog {...props} openScan={openScan} onOpenScan={setOpenScan} />;
}
