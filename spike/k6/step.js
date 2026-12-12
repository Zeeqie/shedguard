// One load level: constant arrival rate (open model), so a slow server
// cannot slow the client down - overload shows up as latency/errors.
import http from 'k6/http';
import { check } from 'k6';

const RATE = parseInt(__ENV.RATE || '10');
const DURATION = __ENV.DURATION || '40s';
const TARGET = __ENV.TARGET || 'http://localhost:8080';
const WORK_MS = __ENV.WORK_MS || '10';

export const options = {
  discardResponseBodies: true,
  summaryTrendStats: ['min', 'med', 'avg', 'p(90)', 'p(95)', 'p(99)', 'max'],
  scenarios: {
    step: {
      executor: 'constant-arrival-rate',
      rate: RATE, timeUnit: '1s', duration: DURATION,
      preAllocatedVUs: Math.max(10, RATE), maxVUs: Math.max(50, RATE * 6),
    },
  },
};

export default function () {
  const r = http.get(`${TARGET}/work?work_ms=${WORK_MS}`, { timeout: '5s' });
  check(r, { 'status 200': (x) => x.status === 200 });
}

// Same output path on host and in-cluster: JSON between markers on stdout.
export function handleSummary(data) {
  return { stdout: '\n===K6_SUMMARY_BEGIN===\n' + JSON.stringify(data) + '\n===K6_SUMMARY_END===\n' };
}
