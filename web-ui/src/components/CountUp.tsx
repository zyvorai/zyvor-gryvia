// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useCountUp } from '@/lib/useCountUp'

/** A figure that counts up to its value. Integers stay integers while moving; `format` renders the final look. */
export default function CountUp({
  value,
  format,
  suffix = '',
}: {
  value: number | undefined
  format?: (n: number) => string
  suffix?: string
}) {
  const shown = useCountUp(value)
  if (shown === undefined) return <>—</>
  const moving = Number.isFinite(value) && shown !== value
  const n = moving && Number.isInteger(value) ? Math.round(shown) : shown
  return <>{(format ? format(n) : String(n)) + suffix}</>
}
