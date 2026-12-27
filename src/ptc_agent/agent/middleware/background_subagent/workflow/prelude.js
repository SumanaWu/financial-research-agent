// Wrapped in an IIFE so the captured host functions stay in closure scope: the
// runtime rewrites top-level `const` to `var`, which would republish them as
// global properties and undo the delete below.
(function () {
  const hostAgent = __host_agent;
  const hostAgentResult = __host_agent_result;
  const hostPhase = __host_phase;
  const hostLog = __host_log;
  const hostResearch = __host_research;
  const hostCall = __host_call;
  // The host bindings take raw arguments and skip the argument checks these
  // wrappers perform, so a script must not be able to reach them directly.
  delete globalThis.__host_agent;
  delete globalThis.__host_agent_result;
  delete globalThis.__host_phase;
  delete globalThis.__host_log;
  delete globalThis.__host_research;
  delete globalThis.__host_call;

  // Captured before any script code runs, so reassigning globalThis.TypeError
  // cannot redirect the check below. Mutating the native constructor itself
  // still can — this guards accidental shadowing, not a hostile script.
  const NativeTypeError = TypeError;
  const NativeReferenceError = ReferenceError;

  // One checked host call: an operation the run refused as invalid fails
  // identically every retry, so it is the script's bug, thrown in the class the
  // escalation reads. Child and infrastructure failures keep the absorbable
  // Error shape.
  const call = async (host, where, text, opts) => {
    if (typeof text !== "string" || text.length === 0)
      throw new NativeTypeError(`${where}, opts): ${where.split("(")[1]} must be a non-empty string`);
    if (opts !== undefined && (typeof opts !== "object" || opts === null || Array.isArray(opts)))
      throw new NativeTypeError(`${where}, opts): opts must be a plain object`);
    const response = JSON.parse(await host(text, opts ?? {}));
    if (!response.ok) {
      if (response.usage) throw new NativeTypeError(response.error);
      if (response.input) { const stop = new Error(response.error); stop.name = "NeedsInput"; throw stop; }
      throw new Error(response.error);
    }
    return response.value;
  };

  globalThis.agent = async function agent(prompt, opts) {
    return call(hostAgent, "agent(prompt", prompt, opts);
  };

  // The same dispatch with the reason it failed: {ok, value, reason, detail}.
  // reason: timeout, invalid_schema, rate_limited, provider_error, suspended,
  // cancelled, cap_reached or error.
  globalThis.agentResult = async function agentResult(prompt, opts) {
    return call(hostAgentResult, "agentResult(prompt", prompt, opts);
  };

  // Fixed company-research program steps, each only for a workflow whose card
  // holds the permission it needs, on this thread's research or a delivered
  // one named by the param `research`.
  globalThis.research = async function research(action, opts) {
    return call(hostResearch, "research(action", action, opts);
  };

  // A program action any workflow can use: evidence, lookup, check_claims,
  // render_claims, board_read, board_post, capabilities, check_plan, data.
  globalThis.act = async function act(action, opts) {
    return call(hostCall, "act(action", action, opts);
  };

  // Another workflow as one step of this one (one level deep), with this run's
  // dispatch cap, concurrency and ledger. Returns what that workflow returns.
  globalThis.workflow = async function workflow(name, params) {
    if (typeof name !== "string" || !name) throw new NativeTypeError("workflow(name, params): name must be a non-empty string");
    return call(hostCall, "workflow(name", "workflow", { name, params: params ?? {} });
  };

  // Dynamic collaboration as one step: a plan made for `goal`, run and checked.
  globalThis.team = async function team(goal, opts) {
    return globalThis.workflow("team", { goal, ...(opts ?? {}) });
  };

  // Instructions sent to this run since it last looked: [{text, from}].
  globalThis.inbox = async function inbox() {
    return call(hostCall, "inbox(name", "inbox", {});
  };

  // A decision only the user can make. Returns the answer when the run was
  // given one; otherwise the run ends here, asks, and is started again from
  // its finished steps.
  globalThis.askUser = async function askUser(question, opts) {
    if (typeof question !== "string" || !question) throw new NativeTypeError("askUser(question, opts): question must be a non-empty string");
    return call(hostCall, "askUser(question", "ask_user", { question, ...(opts ?? {}) });
  };

  globalThis.phase = function phase(title) { hostPhase(String(title)); };
  globalThis.log = function log(message) { hostLog(String(message)); };

  // Deliberate throws — a child failure, a script's own Error — keep the
  // documented absorb-to-null contract. TypeError and ReferenceError are the
  // engine's spontaneous verdict on broken code: every retry hits them again,
  // and a null there is indistinguishable from "the child failed" (a real run
  // once reported 0/6 while all six children succeeded). Those rethrow — and
  // uncaught, end the run where the bug executed. SyntaxError and RangeError
  // stay absorbable: JSON.parse on child output throws on bad data, not a
  // broken script.
  const isScriptBug = (e) =>
    e instanceof NativeTypeError || e instanceof NativeReferenceError || Boolean(e && e.name === "NeedsInput");

  // The reason line must never out-fail the failure it describes: a broken
  // toString() would otherwise escalate an absorbable error.
  const describe = (e) => {
    try { return String(e); }
    catch { try { return Object.prototype.toString.call(e); } catch { return "unprintable error"; } }
  };

  const absorb = (e, where) => {
    if (isScriptBug(e)) throw e;
    hostLog(`[runtime] ${where} → null: ${describe(e)}`);
    return null;
  };

  // A slot may be a thunk or an already-started promise: scripts write the
  // idiomatic `parallel([agent(...)])` as readily as the documented thunk form,
  // and by then the children are dispatched — invoking is impossible, and
  // treating the slot as an error would silently null a healthy child. Await
  // those instead. Anything else is the script's bug and says so: a slot of
  // plain values (`parallel(args.tickers)`) would otherwise resolve to the
  // tickers having dispatched nothing — an answer indistinguishable from work.
  const awaited = (value, where) => {
    const thenable =
      value !== null && typeof value === "object" && typeof value.then === "function";
    if (thenable) return value;
    throw new NativeTypeError(
      `${where}: expected a function or a promise, got ${value === null ? "null" : typeof value}`
    );
  };

  // Promise.all carries the escalation: a rethrown script bug rejects the whole
  // call on the spot, while its reactions on every element keep sibling
  // rejections handled.
  globalThis.parallel = async function parallel(thunks) {
    if (!Array.isArray(thunks)) throw new NativeTypeError("parallel(thunks): thunks must be an array");
    return Promise.all(thunks.map((t, i) =>
      Promise.resolve()
        .then(() => (typeof t === "function" ? t() : awaited(t, `parallel slot ${i}`)))
        .catch((e) => absorb(e, `parallel slot ${i}`))
    ));
  };

  globalThis.pipeline = async function pipeline(items, ...stages) {
    if (!Array.isArray(items)) throw new NativeTypeError("pipeline(items, ...stages): items must be an array");
    return Promise.all(items.map(async (item, index) => {
      let prev = item;
      for (let s = 0; s < stages.length; s++) {
        const stage = stages[s];
        try {
          prev = await (typeof stage === "function"
            ? stage(prev, item, index)
            : awaited(stage, `pipeline stage ${s}`));
        }
        catch (e) { return absorb(e, `pipeline item ${index} stage ${s}`); }
      }
      return prev;
    }));
  };

  for (const k of ["agent", "agentResult", "research", "act", "workflow", "team", "inbox", "askUser", "phase", "log", "parallel", "pipeline"]) {
    Object.defineProperty(globalThis, k, { writable: false, configurable: false });
  }
})();
