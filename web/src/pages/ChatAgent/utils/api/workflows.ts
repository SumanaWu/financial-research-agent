import { api } from '@/api/client';

/** A JSON Schema property as a workflow's card declares its params. */
export interface ParamSchema {
  type?: string;
  description?: string;
  enum?: unknown[];
  default?: unknown;
  properties?: Record<string, ParamSchema>;
  required?: string[];
}

export interface WorkflowEntry {
  name: string;
  description: string | null;
  /** null when this listing did not compile it. */
  valid: boolean | null;
  source: 'builtin' | 'plugin' | 'saved';
  use_when: string;
  params: ParamSchema;
  /** "research": runs only in a company-research thread. */
  where: string;
  permissions: string[];
}

export interface Rehearsal {
  ok: boolean;
  error?: string | null;
  dispatches?: number;
  max_dispatches?: number;
  layers?: number;
  steps?: string[];
  when_a_step_fails?: Record<string, string>;
}

/** What starting a workflow sends beside the message: the server makes the call. */
export interface WorkflowStart {
  name?: string;
  params?: Record<string, unknown>;
  resume_from?: string;
  answers?: Record<string, string>;
}

const BASE = '/api/v1/workflows';

export async function listWorkflows(): Promise<WorkflowEntry[]> {
  return (await api.get(`${BASE}/`)).data;
}

export async function readWorkflow(name: string): Promise<{ content: string }> {
  return (await api.get(`${BASE}/${encodeURIComponent(name)}`)).data;
}

export async function rehearseWorkflow(name: string, params?: Record<string, unknown>): Promise<Rehearsal> {
  return (await api.post(`${BASE}/${encodeURIComponent(name)}/rehearse`, { params: params ?? null })).data;
}

export async function deleteWorkflow(name: string): Promise<void> {
  await api.delete(`${BASE}/${encodeURIComponent(name)}`);
}
