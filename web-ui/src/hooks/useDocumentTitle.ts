// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useEffect } from 'react'
import { useProductName } from '@/lib/brand'

/** Sets the browser tab/history title to "<title> · <product>" while the page is mounted. */
export function useDocumentTitle(title: string): void {
  const product = useProductName()
  useEffect(() => {
    const previous = document.title
    document.title = title ? `${title} · ${product}` : product
    return () => {
      document.title = previous
    }
  }, [title, product])
}
