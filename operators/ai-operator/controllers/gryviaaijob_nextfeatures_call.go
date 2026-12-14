// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

// Integration note:
// In reconcileAIJob (gryviaaijob_controller.go), immediately after the admissionGate call,
// add the following line so next-feature configs are observed on every reconcile:
//
//	// Surface next-feature intent (hybrid, inference, carbon, isolation, reclaim).
//	r.applyNextFeatureHints(ctx, job)
//
// The helper only logs; it never mutates status or rejects jobs.
// Full scoring remains follow-on work.
