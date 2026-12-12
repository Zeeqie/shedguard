// Checks only (not an experiment): one path at one constant arrival rate.
// Used for the shed-cost and CPU-tool checks so they never hit /checkout.
// Env: PATH_TO (required, e.g. /analytics), RATE (req/s, integer), DURATION (default 70s),
//      TARGET (default http://shop.shop.svc.cluster.local)
import http from 'k6/http';
import { check } from 'k6';

const PATH_TO = __ENV.PATH_TO;
if (!PATH_TO || PATH_TO === '/checkout') throw new Error('PATH_TO is required and must not be /checkout');
const RATE = parseInt(__ENV.RATE || '0', 10);
if (!(RATE > 0) || String(RATE) !== __ENV.RATE) throw new Error('RATE must be a positive integer (req/s)');
const VUS = Math.ceil(RATE * 5 * 1.5); // same VU rule as mix.js

export const options = {
  discardResponseBodies: true,
  summaryTrendStats: ['min', 'med', 'avg', 'p(50)', 'p(99)', 'max'],
  scenarios: {
    fixed: {
      executor: 'constant-arrival-rate',
      rate: RATE, timeUnit: '1s', duration: __ENV.DURATION || '70s',
      preAllocatedVUs: VUS, maxVUs: VUS,
      tags: { path: PATH_TO },
    },
  },
  thresholds: { dropped_iterations: ['count>=0'], http_reqs: ['count>=0'] },
};

export default function () {
  const res = http.get(`${__ENV.TARGET || 'http://shop.shop.svc.cluster.local'}${PATH_TO}`, { timeout: '5s' });
  check(res, { status: (r) => r.status === 200 || r.status === 503 });
}

export function handleSummary(data) {
  return { stdout: '\n===K6_SUMMARY_BEGIN===\n' + JSON.stringify(data) + '\n===K6_SUMMARY_END===\n' };
}
