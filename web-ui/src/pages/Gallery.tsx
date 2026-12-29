// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import { Link } from 'react-router-dom'
import PageHero from '@/components/PageHero'
import { TEMPLATES, templatePath } from '@/lib/gallery'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'

export default function Gallery() {
  useDocumentTitle('Launch gallery')
  return (
    <>
      <PageHero
        eyebrow="Launch gallery"
        title="Start from a ready-made workload."
        lede="Pick one to open a filled-in form. You see the cost estimate and can change anything before you submit."
      />
      <div className="grid">
        {TEMPLATES.map((t) => (
          <section key={t.id} className="card" aria-labelledby={`tpl-${t.id}`}>
            <p className="eyebrow">{t.kind === 'job' ? 'Job' : 'Workspace'}</p>
            <h2 className="card-title" id={`tpl-${t.id}`}>
              {t.title}
            </h2>
            <p>{t.blurb}</p>
            <div className="row">
              {t.facts.map((f) => (
                <span key={f} className="pill">
                  {f}
                </span>
              ))}
            </div>
            <p className="faint">You provide: {t.youProvide}</p>
            <div className="toolbar">
              <Link to={templatePath(t)} className="buttonlike primary" aria-label={`Use the ${t.title} template`}>
                Use template
              </Link>
            </div>
          </section>
        ))}
      </div>
    </>
  )
}
