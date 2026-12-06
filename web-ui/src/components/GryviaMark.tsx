// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { useId } from 'react'

/**
 * The Gryvia mark: a "G" drawn as an open ring (the cluster), its crossbar ending in a lit node (the GPU being
 * scheduled). The ring takes a blue-to-violet gradient; the node pulses when motion is allowed (gryvia.css).
 */
export default function GryviaMark({ className = 'gryvia-mark', title }: { className?: string; title?: string }) {
  const id = useId().replace(/:/g, '')
  return (
    <svg viewBox="0 0 32 32" className={className} aria-hidden={title ? undefined : true} role={title ? 'img' : undefined}>
      {title ? <title>{title}</title> : null}
      <defs>
        <linearGradient id={`${id}-g`} x1="4" y1="4" x2="28" y2="28" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#64d2ff" />
          <stop offset="0.55" stopColor="#0a84ff" />
          <stop offset="1" stopColor="#bf5af2" />
        </linearGradient>
      </defs>
      <path d="M25.2 9.6A11 11 0 1 0 27 16.8" fill="none" stroke={`url(#${id}-g)`} strokeWidth="3.4" strokeLinecap="round" />
      <path d="M27 16.8H17.6" fill="none" stroke={`url(#${id}-g)`} strokeWidth="3.4" strokeLinecap="round" />
      <circle className="gryvia-mark-node" cx="17.6" cy="16.8" r="2.1" fill="#fff" />
    </svg>
  )
}

export function GryviaLockup({ markClassName, word = 'Gryvia' }: { markClassName?: string; word?: string }) {
  return (
    <span className="gryvia-lockup">
      <GryviaMark className={markClassName} />
      <span className="gryvia-wordmark">{word}</span>
    </span>
  )
}
