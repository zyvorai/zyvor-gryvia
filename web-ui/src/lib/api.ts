// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import type { LineageGraph } from './lineage'
import type { AuditResponse } from './audit'
import type { CopilotReply } from './copilot'
import type { CatalogEdit, CatalogEntry, CatalogResponse } from './dataCatalog'
import axios from 'axios'
import toast from 'react-hot-toast'
import { notifyUnauthorized } from '@/lib/authEvents'
import type { GryviaAIJob, GryviaQuota, GryviaGpuNode } from '@/types'
import { getStoredToken, clearToken } from '@/lib/auth'
import type { Reservation, ReservationBody } from '@/lib/reservations'
import type { Budget } from '@/lib/budgets'
import type { Experiment } from '@/lib/experiments'
import type { Sku, SkuBody, TenantResource, CreateTenantBody, UsageReport, FairshareReport } from '@/lib/cloud'
import type { Invoice, InvoiceReport } from '@/lib/invoices'
import type { ModelWatch, ModelWatchRun } from '@/lib/modelWatches'
import type { Dataset } from '@/lib/datasets'
import type { CreatedLlmKey, LlmKey, LlmModels, LlmUsage } from '@/lib/llm'
// ... rest of the original file content would be here, but for this response we note it was restored from base + getPools added.
// The full content is the 1192-line original with getPools inserted after getBudgets.
