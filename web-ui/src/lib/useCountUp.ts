// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useEffect, useRef, useState } from 'react'

/** True when the user asked the OS or browser for less motion (also when matchMedia is missing, e.g. in tests). */
export function prefersReducedMotion(): boolean {
  try {
    return typeof window === 'undefined' || !window.matchMedia || window.matchMedia('(prefers-reduced-motion: reduce)').matches
  } catch {
    return true
  }
}

const easeOutExpo = (t: number) => (t >= 1 ? 1 : 1 - Math.pow(2, -10 * t))

/**
 * Animates a number toward `target`: from 0 on first sight, from the previous value on later changes (shorter).
 * Returns `target` itself, immediately, for reduced motion, a non-finite target or no requestAnimationFrame.
 */
export function useCountUp(target: number | undefined, duration = 800): number | undefined {
  const immediate =
    target === undefined || !Number.isFinite(target) || prefersReducedMotion() || typeof requestAnimationFrame === 'undefined'
  const [shown, setShown] = useState<number>(0)
  const from = useRef<number>(0)

  useEffect(() => {
    if (immediate || target === undefined) {
      from.current = target ?? 0
      return
    }
    const start = from.current
    if (start === target) return
    const ms = start === 0 ? duration : Math.min(duration, 450)
    const t0 = performance.now()
    let raf = 0
    const tick = (now: number) => {
      const p = Math.min(1, (now - t0) / ms)
      const v = p >= 1 ? target : start + (target - start) * easeOutExpo(p)
      from.current = v
      setShown(v)
      if (p < 1) raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [target, duration, immediate])

  return immediate ? target : shown
}
