/**
 * API client for SiteBlitz Lead Intelligence OS
 * Communicates with FastAPI backend via Vite proxy (/api and /health)
 */

// FastAPI sends `detail` as a string for HTTP errors but as a list of {loc, msg} for 422
// validation errors. Passing that list to `new Error()` showed "[object Object]" in the UI.
function errorMessage(body, fallback) {
  const detail = body ? (body.detail ?? body.message) : undefined
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail) && detail.length) {
    return detail
      .map((e) => {
        const field = Array.isArray(e?.loc) ? e.loc.filter((p) => !['body', 'query', 'path'].includes(p)).join('.') : ''
        const msg = e?.msg || 'Invalid value'
        return field ? `${field}: ${msg}` : msg
      })
      .join('; ')
  }
  return fallback
}

// Every API route needs the owner's session (backend/app/auth.py). A 401 means the session ended or never began:
// App listens for this event and shows the sign-in screen.
async function apiFetch(endpoint, options) {
  const res = await fetch(endpoint, options)
  if (res.status === 401 && endpoint !== '/api/v1/auth/login') window.dispatchEvent(new Event('sb:signed-out'))
  return res
}

async function request(endpoint, options = {}) {
  const headers = {
    'Content-Type': 'application/json',
    ...(options.headers || {}),
  }

  const res = await apiFetch(endpoint, {
    ...options,
    headers,
  })

  if (!res.ok) {
    let errorDetail = `Request failed (${res.status})`
    try {
      errorDetail = errorMessage(await res.json(), errorDetail)
    } catch {
      // Body was not JSON (e.g. proxy error page): keep the status-code message.
    }
    throw new Error(errorDetail)
  }

  return res.json()
}

export const api = {
  // India places (backend/app/api/v1/places.py). Filters: state, city, category, needs_website, has_email, has_whatsapp, q;
  // sort: id | score | state_rank. leaderboard: states ranked by hot leads.
  places: {
    summary: async () => request('/api/v1/places/summary'),
    facets: async (params = {}) => request(`/api/v1/places/facets?${qs(params)}`),
    list: async (params = {}) => request(`/api/v1/places?${qs(params)}`),
    leaderboard: async () => request('/api/v1/places/leaderboard'),
    hot: async (params = {}) => request(`/api/v1/places/hot?${qs(params)}`),
    get: async (id) => request(`/api/v1/places/${id}`),
    exportUrl: (params = {}) => `/api/v1/places/export?${qs(params)}`,
  },
  auth: {
    me: async () => request('/api/v1/auth/me'),
    login: async (username, password) => request('/api/v1/auth/login', {
      method: 'POST', body: JSON.stringify({ username, password }),
    }),
    logout: async () => request('/api/v1/auth/logout', { method: 'POST' }),
  },

  health: async () => {
    const res = await fetch('/health')
    if (!res.ok) throw new Error('Backend offline')
    return res.json()
  },

  businesses: {
    list: async (params = {}) => {
      const query = new URLSearchParams()
      for (const [key, val] of Object.entries(params)) {
        if (val !== undefined && val !== null && val !== '') {
          query.append(key, val)
        }
      }
      const qs = query.toString()
      return request(`/api/v1/businesses${qs ? `?${qs}` : ''}`)
    },
    get: async (id) => request(`/api/v1/businesses/${id}`),
    update: async (id, data) => request(`/api/v1/businesses/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
    stats: async () => request('/api/v1/businesses/stats/overview'),
    // Download link for CSV (all columns) or PDF (summary table) of the businesses matching params.
    exportUrl: (params = {}, format = 'csv') => {
      const query = new URLSearchParams({ format })
      for (const [key, val] of Object.entries(params)) {
        if (val !== undefined && val !== null && val !== '') query.append(key, val)
      }
      return `/api/v1/businesses/export?${query.toString()}`
    },
  },

  sources: {
    list: async () => request('/api/v1/sources'),
    get: async (id) => request(`/api/v1/sources/${id}`),
    create: async (data) => request('/api/v1/sources', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
    update: async (id, data) => request(`/api/v1/sources/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
    jobs: async (sourceId, limit = 20) => request(`/api/v1/sources/${sourceId}/jobs?limit=${limit}`),
  },

  discovery: {
    run: async (payload) => request('/api/v1/discovery/run', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
    importCsv: async (file, countryCode = '', delimiter = ',') => {
      const formData = new FormData()
      formData.append('file', file)
      if (countryCode) formData.append('country_code', countryCode)
      formData.append('delimiter', delimiter)

      const res = await apiFetch('/api/v1/discovery/import-csv', {
        method: 'POST',
        body: formData,
      })

      if (!res.ok) {
        let errorDetail = `Upload failed (${res.status})`
        try {
          errorDetail = errorMessage(await res.json(), errorDetail)
        } catch {
          // Body was not JSON: keep the status-code message.
        }
        throw new Error(errorDetail)
      }

      return res.json()
    },
    jobs: async (limit = 20) => request(`/api/v1/discovery/jobs?limit=${limit}`),
    jobStatus: async (jobId) => request(`/api/v1/discovery/jobs/${jobId}`),
  },

  opportunities: {
    list: async (params = {}) => {
      const query = new URLSearchParams()
      for (const [key, val] of Object.entries(params)) {
        if (val !== undefined && val !== null && val !== '') {
          query.append(key, val)
        }
      }
      const qs = query.toString()
      return request(`/api/v1/opportunities${qs ? `?${qs}` : ''}`)
    },
    get: async (id) => request(`/api/v1/opportunities/${id}`),
    update: async (id, data) => request(`/api/v1/opportunities/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
    stats: async () => request('/api/v1/opportunities/stats/overview'),
    evaluate: async (businessId) => request(`/api/v1/opportunities/evaluate-business/${businessId}`, {
      method: 'POST',
    }),
    batchEvaluate: async (limit = 25) => request(`/api/v1/opportunities/batch-evaluate?limit=${limit}`, {
      method: 'POST',
    }),
    audits: async (businessId) => request(`/api/v1/opportunities/audits/${businessId}`),
  },

  contacts: {
    list: async (params = {}) => {
      const q = new URLSearchParams()
      if (params.page) q.set('page', params.page)
      if (params.pageSize) q.set('page_size', params.pageSize)
      if (params.roleLevel) q.set('role_level', params.roleLevel)
      if (params.emailStatus) q.set('email_status', params.emailStatus)
      if (params.minScore) q.set('min_score', params.minScore)
      if (params.search) q.set('search', params.search)
      if (params.businessId) q.set('business_id', params.businessId)
      return request(`/api/v1/contacts?${q.toString()}`)
    },
    stats: async () => request('/api/v1/contacts/stats/overview'),
    enrichBusiness: async (businessId) => request(`/api/v1/contacts/enrich-business/${businessId}`, {
      method: 'POST',
    }),
    batchEnrich: async (limit = 25) => request(`/api/v1/contacts/batch-enrich?limit=${limit}`, {
      method: 'POST',
    }),
    verifyEmail: async (email) => request('/api/v1/contacts/verify-email', {
      method: 'POST',
      body: JSON.stringify({ email }),
    }),
  },

  qualification: {
    listLeads: async (params = {}) => {
      const q = new URLSearchParams()
      if (params.page) q.set('page', params.page)
      if (params.pageSize) q.set('page_size', params.pageSize)
      if (params.status) q.set('status', params.status)
      if (params.minScore) q.set('min_score', params.minScore)
      if (params.country) q.set('country', params.country)
      if (params.search) q.set('search', params.search)
      return request(`/api/v1/qualification/leads?${q.toString()}`)
    },
    getLead: async (id) => request(`/api/v1/qualification/leads/${id}`),
    stats: async () => request('/api/v1/qualification/leads/stats/overview'),
    updateStatus: async (id, data) => request(`/api/v1/qualification/leads/${id}/status`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
    qualifyBusiness: async (businessId) => request(`/api/v1/qualification/qualify-business/${businessId}`, {
      method: 'POST',
    }),
    batchQualify: async (limit = 25) => request(`/api/v1/qualification/batch-qualify?limit=${limit}`, {
      method: 'POST',
    }),
    listOptOuts: async (params = {}) => {
      const q = new URLSearchParams()
      if (params.page) q.set('page', params.page)
      if (params.pageSize) q.set('page_size', params.pageSize)
      if (params.search) q.set('search', params.search)
      return request(`/api/v1/qualification/opt-outs?${q.toString()}`)
    },
    addOptOut: async (data) => request('/api/v1/qualification/opt-outs', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  },

  campaigns: {
    list: async () => request('/api/v1/campaigns'),
    get: async (id) => request(`/api/v1/campaigns/${id}`),
    create: async (data) => request('/api/v1/campaigns', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
    enroll: async (id, limit = 50) => request(`/api/v1/campaigns/${id}/enroll?limit=${limit}`, {
      method: 'POST',
    }),
    dispatch: async (id, batchSize = 10) => request(`/api/v1/campaigns/${id}/dispatch?batch_size=${batchSize}`, {
      method: 'POST',
    }),
    getPipeline: async () => request('/api/v1/campaigns/pipeline/crm'),
    updateDealStage: async (dealId, data) => request(`/api/v1/campaigns/pipeline/crm/${dealId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
    simulateReply: async (data) => request('/api/v1/campaigns/replies/simulate', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
    getFunnel: async () => request('/api/v1/campaigns/analytics/funnel'),
  },

  leadRadar: {
    evaluate: async (data) => request('/api/v1/lead-radar/evaluate', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
    absenceCertificate: async (data) => request('/api/v1/lead-radar/absence-certificate', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
    revenueEstimate: async (data) => request('/api/v1/lead-radar/revenue-estimate', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
    mumbaiFunnel: async (data = {}) => request('/api/v1/lead-radar/mumbai-funnel', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
    cityBaselines: async () => request('/api/v1/lead-radar/regions/baselines'),
    cityBaseline: async (city) => request(`/api/v1/lead-radar/regions/baselines/${encodeURIComponent(city)}`),
    regionalProfiles: async () => request('/api/v1/lead-radar/regions/profiles'),
    evaluations: async (params = {}) => {
      const q = new URLSearchParams()
      if (params.segment) q.set('segment', params.segment)
      if (params.recipe) q.set('recipe', params.recipe)
      if (params.limit) q.set('limit', params.limit)
      const queryStr = q.toString()
      return request(`/api/v1/lead-radar/evaluations${queryStr ? `?${queryStr}` : ''}`)
    },
  },

  // Map points + live source health (redesign v2)
  points: async (params = {}) => request(`/api/v1/businesses/points?${qs(params)}`),
  sourceHealth: async (slug) => request(`/api/v1/discovery/source-health/${slug}`),

  // Website Intelligence (phase 2): verdicts, need score, tiers, evidence, labels, contact log
  intelligence: {
    assess: async (id, includeFranchises = false) => request(`/api/v1/intelligence/assess/${id}?include_franchises=${includeFranchises}`, { method: 'POST' }),
    assessBatch: async (params = {}) => request(`/api/v1/intelligence/assess-batch?${qs(params)}`, { method: 'POST' }),
    leads: async (params = {}) => request(`/api/v1/intelligence/leads?${qs(params)}`),
    stats: async () => request('/api/v1/intelligence/stats'),
    detail: async (id) => request(`/api/v1/intelligence/business/${id}`),
    manualSearch: async (id, body) => request(`/api/v1/intelligence/business/${id}/manual-search`, { method: 'POST', body: JSON.stringify(body) }),
    activity: async (id, body) => request(`/api/v1/intelligence/business/${id}/activity`, { method: 'POST', body: JSON.stringify(body) }),
    label: async (id, body) => request(`/api/v1/intelligence/business/${id}/label`, { method: 'POST', body: JSON.stringify(body) }),
    contactLog: async (id, body) => request(`/api/v1/intelligence/business/${id}/contact-log`, { method: 'POST', body: JSON.stringify(body) }),
  },

  // Email engine v2 (E1-E3): eligibility, founder checks, sending state, the batch screen
  outreach: {
    allowance: async (date) => request(`/api/v1/outreach/batches/allowance?${qs({ date })}`),
    candidates: async (params = {}) => request(`/api/v1/outreach/batches/candidates?${qs(params)}`),
    batches: async () => request('/api/v1/outreach/batches?limit=10'),
    batch: async (id) => request(`/api/v1/outreach/batches/${id}`),
    createBatch: async (body) => requestDetailed('/api/v1/outreach/batches', { method: 'POST', body: JSON.stringify(body) }),
    continueWriting: async (id) => requestDetailed(`/api/v1/outreach/batches/${id}/write`, { method: 'POST' }),
    approve: async (id, body) => requestDetailed(`/api/v1/outreach/batches/${id}/approve`, { method: 'POST', body: JSON.stringify(body) }),
    reject: async (id, body) => requestDetailed(`/api/v1/outreach/batches/${id}/reject`, { method: 'POST', body: JSON.stringify(body) }),
    pendingConfirmations: async () => request('/api/v1/outreach/confirmations/pending?limit=50'),
    confirm: async (body) => request('/api/v1/outreach/confirmations', { method: 'POST', body: JSON.stringify(body) }),
    clearPause: async (body) => requestDetailed('/api/v1/outreach/pauses', { method: 'POST', body: JSON.stringify(body) }),
  },
}

// Like request(), but a refusal keeps its structured detail ({code, message, refused, ...}) on the Error, so the
// batch screen can show the server's own message and mark the refused rows (E3: the 11th lead on a 10-a-day day).
async function requestDetailed(endpoint, options = {}) {
  const res = await apiFetch(endpoint, { ...options, headers: { 'Content-Type': 'application/json', ...(options.headers || {}) } })
  let body = null
  try { body = await res.json() } catch { body = null }
  if (!res.ok) {
    const detail = body ? body.detail : undefined
    const structured = detail && typeof detail === 'object' && !Array.isArray(detail) && typeof detail.message === 'string'
    const error = new Error(structured ? detail.message : errorMessage(body, `Request failed (${res.status})`))
    error.status = res.status
    error.detail = detail
    throw error
  }
  return body
}

// Query string from an object, skipping empty values.
function qs(params) {
  const query = new URLSearchParams()
  for (const [key, val] of Object.entries(params)) {
    if (val !== undefined && val !== null && val !== '') query.append(key, val)
  }
  return query.toString()
}

export default api
