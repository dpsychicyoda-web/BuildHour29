import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { containsIdentifier } from '../src/privacy.js';

const cases = JSON.parse(readFileSync(new URL('../../tests/fixtures/privacy.json', import.meta.url), 'utf8'));
test('rejects all synthetic identifier cases before submission', () => {
  for (const { kind, question } of cases.reject) assert.equal(containsIdentifier(question), true, kind);
});
test('accepts all shared ordinary scheme questions', () => {
  for (const question of cases.accept) assert.equal(containsIdentifier(question), false, question);
});
