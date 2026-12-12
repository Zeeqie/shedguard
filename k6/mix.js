// Fixed traffic mix (experiments/PLAN.md "Fixed traffic mix", "Run shape").
// One constant-arrival-rate scenario per route (open model: a slow server can't slow the client).
//
// Env:
//   LEVEL             0.5 | 0.8 | 1 | 6   multiple of 1x (15 req/s) for the measure phase
//   TOTAL_RPS         checks only: total req/s for the measure phase instead of LEVEL
//   WARMUP            1 (default): 60 s at 0.5x first, measure starts at 60 s; 0: no warm-up
//   MEASURE_DURATION  seconds, default 300. If > 120, the measure phase is two scenarios per
//                     route (PLAN.md A6): the first (MEASURE_DURATION - 120) s, then the last
//                     120 s tagged window:steady as well. Both carry phase:measure, so the
//                     primary window (all of measure) is unchanged and the summary also holds
//                     the secondary window. Each scenario has its own VUs (k6 doesn't share
//                     VUs between scenarios), so the split doubles the measure-phase VUs.
//   TARGET            base URL, default http://shop.shop.svc.cluster.local
//   PATH_OVERRIDE     checks only (k6 capacity): send every scenario to this path; route tags
//                     become "<route>@<path>" so the results can't pass for app results
import http from 'k6/http';
import { check } from 'k6';

const BASE_RPM = { checkout: 180, search: 315, recommendations: 270, analytics: 135 }; // 1x, per minute
const SHARE = { checkout: 0.20, search: 0.35, recommendations: 0.30, analytics: 0.15 };
const PATHS = { checkout: '/checkout', search: '/search', recommendations: '/recommendations', analytics: '/analytics' };
const ALLOWED_LEVELS = ['0.5', '0.8', '1', '6'];

const TARGET = __ENV.TARGET || 'http://shop.shop.svc.cluster.local';
const WARMUP = (__ENV.WARMUP || '1') === '1';
const MEASURE_RAW = __ENV.MEASURE_DURATION || '300s';
if (!/^[1-9][0-9]*s?$/.test(MEASURE_RAW)) throw new Error(`MEASURE_DURATION must be whole seconds, e.g. 300s (got ${MEASURE_RAW})`);
const MEASURE_S = parseInt(MEASURE_RAW, 10);
const STEADY_S = 120; // PLAN.md secondary window: the last 120 s (t = 240-360 s)
const OVERRIDE = __ENV.PATH_OVERRIDE || '';

function tagFor(route) {
  return OVERRIDE ? `${route}@${OVERRIDE}` : route;
}

// Exact integer rate per timeUnit: 1m if the per-minute rate is an integer, else 2m (0.5x).
function rateSpec(perMinute, label) {
  for (const minutes of [1, 2]) {
    const r = perMinute * minutes;
    if (Math.abs(r - Math.round(r)) < 1e-9) {
      return { rate: Math.round(r), timeUnit: `${minutes}m`, perSecond: perMinute / 60 };
    }
  }
  throw new Error(`rate for ${label} is not an integer per 1m or 2m: ${perMinute}/min`);
}

function measureRpm(route) {
  if (__ENV.TOTAL_RPS) {
    return parseFloat(__ENV.TOTAL_RPS) * 60 * SHARE[route];
  }
  const level = __ENV.LEVEL || '1';
  if (!ALLOWED_LEVELS.includes(level)) throw new Error(`LEVEL must be one of ${ALLOWED_LEVELS}`);
  return BASE_RPM[route] * parseFloat(level);
}

function scenario(route, phase, perMinute, startTime, duration, extraTags = {}) {
  const spec = rateSpec(perMinute, `${phase}/${route}`);
  // VUs: enough for every request to wait the full 5 s timeout, plus 50%.
  const vus = Math.ceil(spec.perSecond * 5 * 1.5);
  return {
    executor: 'constant-arrival-rate',
    exec: 'hit',
    rate: spec.rate,
    timeUnit: spec.timeUnit,
    duration,
    startTime,
    preAllocatedVUs: vus,
    maxVUs: vus,
    tags: { route: tagFor(route), phase, ...extraTags },
    env: { ROUTE: route },
  };
}

const scenarios = {};
const thresholds = {
  // Always-true thresholds: they only force k6 to report these tagged submetrics.
  dropped_iterations: ['count>=0'],
  'http_reqs{phase:measure}': ['count>=0'],
  'http_reqs{expected_response:true,phase:measure}': ['count>=0'],
};
for (const route of Object.keys(BASE_RPM)) {
  if (WARMUP) {
    // 0.5x = the 1x per-minute rate per 2 minutes.
    scenarios[`warmup_${route}`] = scenario(route, 'warmup', BASE_RPM[route] * 0.5, '0s', '60s');
  }
  const start = WARMUP ? 60 : 0;
  const t = tagFor(route);
  if (MEASURE_S > STEADY_S) {
    const first = MEASURE_S - STEADY_S;
    scenarios[`measure_${route}`] = scenario(route, 'measure', measureRpm(route), `${start}s`, `${first}s`);
    scenarios[`steady_${route}`] = scenario(route, 'measure', measureRpm(route), `${start + first}s`, `${STEADY_S}s`,
      { window: 'steady' });
    thresholds[`checks{route:${t},window:steady}`] = ['rate>=0'];
    thresholds[`http_req_duration{route:${t},window:steady}`] = ['max>=0'];
    thresholds[`http_reqs{route:${t},window:steady}`] = ['count>=0'];
  } else {
    scenarios[`measure_${route}`] = scenario(route, 'measure', measureRpm(route), `${start}s`, `${MEASURE_S}s`);
  }
  thresholds[`checks{route:${t},phase:measure}`] = ['rate>=0'];
  thresholds[`http_req_duration{route:${t},phase:measure}`] = ['max>=0'];
  thresholds[`http_reqs{route:${t},phase:measure}`] = ['count>=0'];
}

// Per-scenario dropped_iterations: k6 tags this metric with `scenario` only, not with the
// scenario's own tags, so dropped_iterations{phase:measure} would always read 0 (PLAN.md A7).
for (const name of Object.keys(scenarios)) {
  thresholds[`dropped_iterations{scenario:${name}}`] = ['count>=0'];
}

export const options = {
  discardResponseBodies: true,
  summaryTrendStats: ['min', 'med', 'avg', 'p(50)', 'p(90)', 'p(95)', 'p(99)', 'max'],
  scenarios,
  thresholds,
};

export function hit() {
  const route = __ENV.ROUTE; // set per scenario (scenario.env)
  const path = OVERRIDE || PATHS[route];
  const res = http.get(`${TARGET}${path}`, { timeout: '5s' });
  check(res, { 'status 200': (r) => r.status === 200 });
}

// JSON between markers on stdout (collected with kubectl logs).
export function handleSummary(data) {
  return { stdout: '\n===K6_SUMMARY_BEGIN===\n' + JSON.stringify(data) + '\n===K6_SUMMARY_END===\n' };
}
