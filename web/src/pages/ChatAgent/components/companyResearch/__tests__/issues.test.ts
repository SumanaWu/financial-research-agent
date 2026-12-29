import i18n from 'i18next';
import { expect, test } from 'vitest';
import { describeIssue } from '../issues';

test('gap codes read as sentences', async () => {
  await i18n.changeLanguage('zh-CN');
  const t = i18n.t.bind(i18n);
  expect(describeIssue(t, '2024-12-31:equity')).toBe('2024-12-31 这一期缺少股东权益。');
  expect(describeIssue(t, 'Quarterly values unavailable: 2024-03-31:revenue')).toContain('2024-03-31 营业收入');
  expect(describeIssue(t, 'Foreign private issuer: annual reports are 20-F or 40-F, not 10-K and 10-Q')).toContain('20-F');
  expect(describeIssue(t, 'Valuation unavailable: no price or share count on the research dates')).not.toMatch(/no price/);
  expect(describeIssue(t, 'Filing sections not read: 20-F 2025-12-31 (mdna+notes)')).toContain('20-F 2025-12-31 (管理层讨论 / 财报附注)');
  expect(describeIssue(t, 'Filing sections not read: 10-K 2025-12-31')).toContain('10-K 2025-12-31');
});
