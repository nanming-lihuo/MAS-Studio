type Evidence = {
  passed: boolean;
  code_version?: string | null;
  infrastructure_failure?: boolean;
};
type Observation = {
  kind: string;
  node_id?: string | null;
  run_id: string;
  status?: string | null;
  attempt?: number | null;
  test_result_attempt?: number | null;
  test_result?: Evidence | null;
  delivery_check?: Evidence | null;
};

export function resultAttempt(item: Observation): string {
  const attempt = item.test_result_attempt;
  return typeof attempt === 'number' && Number.isInteger(attempt) && attempt >= 0 ? String(attempt) : '未知';
}

export function observationEvidenceText(item: Observation): string {
  const evidence = item.kind === 'node' ? item.test_result : item.delivery_check;
  if (!evidence) return '证据：暂无可用的测试结果或交付检查。';
  const label = item.kind === 'node' ? '测试结果' : '交付检查';
  const attempt = item.kind === 'node' ? `；结果尝试：${resultAttempt(item)}` : '';
  const verdict = evidence.passed
    ? '通过'
    : item.kind === 'node' && evidence.infrastructure_failure
      ? '未能执行（环境）'
      : '未通过';
  return `${label}：${verdict}；代码版本：${evidence.code_version || '不可用'}${attempt}`;
}

export function historicalResultNotice(source: Observation): string | null {
  if (!source?.test_result) return null;
  return `来源快照的测试结果尝试：${resultAttempt(source)}；历史文本及修订中的尝试归属可能不准确，请以来源快照为准，不能据节点当前尝试推断。`;
}

export function defaultObservationText(item: Observation): string {
  const subject = item.kind === 'node' ? `节点 ${item.node_id}` : `运行 ${item.run_id}`;
  const parts = [`${subject}的当前状态：${item.status || '未知'}`];
  if (item.kind === 'node') parts.push(`当前尝试：${item.attempt ?? '未知'}`);
  if (item.kind === 'node' ? item.test_result : item.delivery_check) parts.push(observationEvidenceText(item));
  return parts.join('；') + '。';
}
