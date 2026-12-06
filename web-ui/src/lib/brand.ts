// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useSyncExternalStore } from 'react'

/** The operator's own name, logo and support link for the console (chart apiGateway.branding; logoUrl is same-origin or data:). */
export interface Branding {
  name: string
  logoUrl?: string
  supportUrl?: string
}

export const DEFAULT_PRODUCT = 'Gryvia'

let productName = DEFAULT_PRODUCT
const listeners = new Set<() => void>()

/** Set once the gateway's auth config is known; page titles follow it. */
export function setProductName(name: string | undefined) {
  productName = name || DEFAULT_PRODUCT
  listeners.forEach((l) => l())
}

export function getProductName(): string {
  return productName
}

export function useProductName(): string {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    getProductName,
  )
}
