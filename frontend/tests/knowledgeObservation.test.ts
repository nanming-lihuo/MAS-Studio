import assert from 'node:assert/strict';
import { test } from 'node:test';
import { defaultObservationText, historicalResultNotice, observationEvidenceText } from '../src/knowledgeObservation.ts';

const node = { kind: 'node', run_id: 'run', node_id: 'node', status: 'running', attempt: 2,
  test_result: { passed: true, code_version: 'v1' } };

test('node result and draft attribute only the evidenced attempt', () => {
  const item = { ...node, test_result_attempt: 1 };
  assert.equal(observationEvidenceText(item), '测试结果：通过；代码版本：v1；结果尝试：1');
  assert.match(defaultObservationText(item), /当前尝试：2；测试结果：通过；代码版本：v1；结果尝试：1/);
});

test('missing or invalid result attempt stays unknown independently of current attempt', () => {
  for (const value of [undefined, null, -1, 1.5, '2']) {
    const item = { ...node, test_result_attempt: value } as any;
    assert.match(observationEvidenceText(item), /结果尝试：未知/);
    assert.match(defaultObservationText(item), /当前尝试：2；测试结果：通过；代码版本：v1；结果尝试：未知/);
  }
  assert.match(observationEvidenceText({ ...node, test_result_attempt: 0 }), /结果尝试：0/);
});

test('historical snapshot warns without changing old text or inferring from current attempt', () => {
  assert.match(historicalResultNotice(node)!, /测试结果尝试：未知/);
  assert.match(historicalResultNotice({ ...node, test_result_attempt: 1 })!, /测试结果尝试：1/);
  assert.match(historicalResultNotice(node)!, /历史文本及修订中的尝试归属可能不准确/);
  assert.equal(historicalResultNotice({ ...node, test_result: null }), null);
});

test('environment-blocked test results are named, not called failures', () => {
  const blocked = { ...node, test_result: { passed: false, code_version: 'v1', infrastructure_failure: true } };
  assert.match(observationEvidenceText(blocked), /测试结果：未能执行（环境）；代码版本：v1/);
  assert.match(observationEvidenceText({ kind: 'run', run_id: 'run', delivery_check: { passed: false, code_version: 'v2', infrastructure_failure: true } }), /交付检查：未通过/);
});

test('no evidence and delivery checks do not invent a test result attempt', () => {
  const absent = { ...node, test_result: null, test_result_attempt: 1 };
  assert.match(observationEvidenceText(absent), /暂无可用/);
  assert.doesNotMatch(defaultObservationText(absent), /结果尝试/);
  const run = { kind: 'run', run_id: 'run', delivery_check: { passed: false, code_version: 'v2' } };
  assert.equal(observationEvidenceText(run), '交付检查：未通过；代码版本：v2');
  assert.doesNotMatch(defaultObservationText(run), /尝试/);
});
