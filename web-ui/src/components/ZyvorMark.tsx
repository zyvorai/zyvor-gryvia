// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

/** zyvor.dev brand: the the Zyvor mark, and the "Z zyvor" lockup (same as Zorvia's). */

export const ZYVOR_URL = 'https://zyvor.dev'
export const ZYVOR_ACCENT = '#ff5a15'

export default function ZyvorMark({ className = 'zyvor-mark', title }: { className?: string; title?: string }) {
  return (
    <svg
      viewBox="0 0 112 112"
      className={className}
      aria-hidden={title ? undefined : true}
      role={title ? 'img' : undefined}
    >
      {title ? <title>{title}</title> : null}
      <rect width="112" height="112" rx="25" fill="#0b0f19" />
      <path d="M27 29h56v14L47 69h36v14H25V69l36-26H27z" fill="#fff" />
      <rect x="77" y="22" width="15" height="15" rx="3" fill="#ff6a1a" />
    </svg>
  )
}

export function ZyvorLockup({ markClassName, showWordmark = true }: { markClassName?: string; showWordmark?: boolean }) {
  return (
    <span className="zyvor-lockup">
      <ZyvorMark className={markClassName} />
      {showWordmark ? <span className="zyvor-wordmark">zyvor</span> : null}
    </span>
  )
}
