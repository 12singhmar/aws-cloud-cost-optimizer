const BASE = 'http://127.0.0.1:8000/api'

async function call(path, options) {
  const res = await fetch(BASE + path, options)
  const body = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(typeof body.detail === 'string' ? body.detail : res.statusText)
  return body
}

function post(path, data) {
  return call(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data || {}) })
}

export const api = {
  info: () => call('/info'),
  instanceTypes: (region) => call(`/instance-types/${region}`),
  estimate: (setup) => post('/estimate', setup),
  profiles: () => call('/profiles'),
  connect: (profile) => post('/connect', { profile }),
  status: () => call('/status'),
  scan: () => post('/scan'),
  report: (scanId) => call(`/report/${scanId}`),
  fix: (scanId, resourceId, action) => post('/fix', { scan_id: scanId, resource_id: resourceId, action }),
  changes: (scanId) => call(`/changes/${scanId}`),
  guard: () => call('/guard'),
  guardStart: () => post('/guard/start'),
  guardStop: () => post('/guard/stop'),
}

// AWS prices are in dollars. The backend sends the dollar-to-rupee rate; we show both.
let usdToInr = 95

export function setRate(rate) {
  usdToInr = rate
}

export function money(v) {
  const rupees = Math.round(Number(v) * usdToInr).toLocaleString('en-IN')
  return `₹${rupees} ($${Number(v).toFixed(2)})`
}

export const KIND_NAMES = {
  instance: 'Server',
  volume: 'Disk',
  elastic_ip: 'IP address',
  snapshot: 'Backup',
  nat_gateway: 'NAT gateway',
  load_balancer: 'Load balancer',
}
