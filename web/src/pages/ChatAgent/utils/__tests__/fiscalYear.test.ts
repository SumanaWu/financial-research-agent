import { expect, it } from 'vitest';
import { fiscalYear } from '../fiscalYear';

it('names a year closing in the first days of January by the year before', () => {
  expect(['2023-12-29', '2025-01-03', '2026-01-02'].map(fiscalYear)).toEqual(['2023', '2024', '2025']);
  expect(['2025-12-31', '2024-06-30', '2025-02-01'].map(fiscalYear)).toEqual(['2025', '2024', '2025']);
});
