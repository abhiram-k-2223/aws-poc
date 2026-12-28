import http from 'k6/http';
import { check, sleep } from 'k6';

const BASE_URL = (__ENV.BASE_URL || '').replace(/\/+$/, '');
if (!BASE_URL) {
  throw new Error('BASE_URL is required, e.g. BASE_URL=https://dxxxx.cloudfront.net k6 run scripts/load_test.js');
}

export const options = {
  scenarios: {
    ticketdesk_load: {
      executor: 'ramping-vus',
      startVUs: 0,
      stages: [
        { duration: '30s', target: 20 },
        { duration: '5m', target: 20 },
        { duration: '30s', target: 0 },
      ],
      gracefulRampDown: '30s',
    },
  },
  thresholds: {
    http_req_failed: ['rate<0.01'],
  },
};

function uniqueSuffix() {
  return `${Date.now()}-${__VU}-${__ITER}-${Math.random().toString(36).slice(2, 8)}`;
}

export default function loadIteration() {
  const iteration = __ITER;

  if (iteration % 10 === 9) {
    const payload = JSON.stringify({
      title: `[load] k6 ticket ${uniqueSuffix()}`,
      description: 'Synthetic ticket created by scripts/load_test.js.',
      category: 'SOFTWARE',
      priority: 'LOW',
    });
    const response = http.post(`${BASE_URL}/api/tickets`, payload, {
      headers: { 'Content-Type': 'application/json' },
      tags: { name: 'POST /api/tickets' },
    });
    check(response, {
      'POST /api/tickets returns 201': (r) => r.status === 201,
    });
  } else {
    const reads = [
      { path: '/health', tag: 'GET /health' },
      { path: '/api/tickets', tag: 'GET /api/tickets' },
      { path: '/api/dashboard/counts', tag: 'GET /api/dashboard/counts' },
    ];
    const target = reads[iteration % reads.length];
    const response = http.get(`${BASE_URL}${target.path}`, {
      tags: { name: target.tag },
    });
    check(response, {
      [`${target.tag} returns 200`]: (r) => r.status === 200,
    });
  }

  sleep(1);
}
