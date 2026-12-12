// 1 VU, 20 it/s, each iteration sleeps 0.5 s -> most iterations dropped, in both scenarios.
import { sleep } from 'k6';
export const options = {
  scenarios: {
    warm: { executor: 'constant-arrival-rate', rate: 20, timeUnit: '1s', duration: '3s', startTime: '0s',
            preAllocatedVUs: 1, maxVUs: 1, tags: { phase: 'warmup' } },
    meas: { executor: 'constant-arrival-rate', rate: 20, timeUnit: '1s', duration: '3s', startTime: '4s',
            preAllocatedVUs: 1, maxVUs: 1, tags: { phase: 'measure' } },
  },
  thresholds: {
    dropped_iterations: ['count>=0'],
    'dropped_iterations{phase:warmup}': ['count>=0'],
    'dropped_iterations{phase:measure}': ['count>=0'],
    'dropped_iterations{scenario:meas}': ['count>=0'],
  },
};
export default function () { sleep(0.5); }
export function handleSummary(d) {
  const out = {};
  for (const k of Object.keys(d.metrics)) if (k.startsWith('dropped')) out[k] = d.metrics[k].values.count;
  return { stdout: JSON.stringify(out) + '\n' };
}
