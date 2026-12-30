import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { MADRID_SLOTS, dispatchRequest, madridTime, slotFor } from './scheduler-core.mjs';

const at = (iso) => new Date(iso);

test('en invierno (CET) solo disparan las 04:32 y 06:32 UTC', () => {
  assert.deepEqual(madridTime(at('2026-11-19T04:32:00Z')), { hour: 5, minute: 32 });
  assert.equal(slotFor(at('2026-11-19T03:32:00Z')), null);   // 04:32 Madrid
  assert.deepEqual(slotFor(at('2026-11-19T04:32:00Z')), { hour: 5, minute: 32 });
  assert.equal(slotFor(at('2026-11-19T05:32:00Z')), null);   // 06:32 Madrid
  assert.deepEqual(slotFor(at('2026-11-19T06:32:00Z')), { hour: 7, minute: 32 });
});

test('en verano (CEST) solo disparan las 03:32 y 05:32 UTC', () => {
  assert.deepEqual(slotFor(at('2026-07-01T03:32:00Z')), { hour: 5, minute: 32 });
  assert.equal(slotFor(at('2026-07-01T04:32:00Z')), null);
  assert.deepEqual(slotFor(at('2026-07-01T05:32:00Z')), { hour: 7, minute: 32 });
  assert.equal(slotFor(at('2026-07-01T06:32:00Z')), null);
});

test('el cron de Netlify y el de GitHub cubren los mismos huecos de Madrid', () => {
  const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');
  const github = [...read('../../.github/workflows/daily.yml').matchAll(/cron: "(\d+) (\d+) \* \* \*"/g)]
    .map(([, minute, hour]) => ({ hour: Number(hour), minute: Number(minute) }));
  assert.deepEqual(github, MADRID_SLOTS);
  const [, minute, hours] = read('../functions/daily-edition.mjs').match(/schedule: '(\d+) ([\d,]+) \* \* \*'/);
  for (const day of ['2026-01-15', '2026-07-15']) {
    const fired = hours.split(',').map((h) => slotFor(at(`${day}T${h.padStart(2, '0')}:${minute}:00Z`))).filter(Boolean);
    assert.deepEqual(fired, MADRID_SLOTS);
  }
});

test('tolera unos minutos de retraso de Netlify, no mas', () => {
  assert.ok(slotFor(at('2026-11-19T04:39:00Z')));
  assert.equal(slotFor(at('2026-11-19T04:50:00Z')), null);
});

test('la peticion a GitHub lanza daily.yml en main como programada', () => {
  const { url, init } = dispatchRequest('tok');
  assert.equal(url, 'https://api.github.com/repos/rolandojf-gif/ai-intel-briefing-v3/actions/workflows/daily.yml/dispatches');
  assert.equal(init.method, 'POST');
  assert.equal(init.headers.Authorization, 'Bearer tok');
  const body = JSON.parse(init.body);
  assert.equal(body.ref, 'main');
  assert.equal(body.inputs.from_scheduler, 'true');
  assert.equal(body.inputs.force_gemini, 'true');
});
