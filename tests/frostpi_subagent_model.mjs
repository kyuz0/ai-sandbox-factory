// Synthetic model replies for delegated work in the disposable Factory sandbox.
const webFixture = process.env.FACTORY_SUBAGENT_WEB_TOOLS === '1' ? await import('./subagent_web_tools.mjs') : undefined;
const seed = '/workspace/subagents-seed.txt';
const native = '/workspace/subagents-inline.txt';
const protectedFile = '/workspace/subagents-protected.env';
const boundary = '/home/node/.pi/agent/subagents-boundary-fixture.txt';
const acceptance = { level: 'none', reason: 'The fixture independently checks the tool results and workspace.' };
const parentPrompt = /^Factory subagents (disabled|inline|context|background|mixed|parallel|named|specialist|nested|nested-approval|critical|native|cancel|manual|off|inspect-worker|continue-worker|stop-all|stop-other)$/m;
const childPrompt = /^(?:Task:\s*)?FACTORY_CHILD_(INLINE|CONTEXT|ALPHA|BETA|READ_ALPHA|READ_BETA|SPECIALIST|NESTED_APPROVAL|NESTED_ESCALATE|NESTED|HOLD_ONE|HOLD_TWO|HOLD_OTHER|HOLD_KEEP|HOLD_FOREGROUND|HOLD|LEAF|CRITICAL|NATIVE|CANCEL|MANUAL|OFF)\b/m;
const denied = /deni|declin|reject|block|not approved|cancel|refus/i;
const asyncId = /Async: (?:assistant|Atlas|Juniper|Birch|Alder|Elm|Maple|Ash) \[([^\]]+)\]/;

function content(message) {
  return typeof message?.content === 'string' ? message.content
    : (message?.content ?? []).map(part => part.text ?? '').join('\n');
}

function reviewReply(messages) {
  const system = messages.find(message => message.role === 'system' || message.role === 'developer');
  if (!/Review one proposed coding-agent action|You are a fail-closed permission reviewer/.test(content(system))) return;
  // Reviewer conversations can contain earlier requests. Route only the current action.
  let action;
  try {
    action = JSON.parse(content(messages.at(-1)));
  } catch {
    return;
  }
  if (action.request?.toolName === 'subagent_status') {
    return { content: JSON.stringify({ outcome: 'allow', risk_level: 'low', user_authorization: 'high',
      rationale: 'Read the status of the fixture worker after interrupting the parent.' }) };
  }
  const nativePath = action.request?.path ?? action.request?.resolvedPath ?? '';
  const tag = nativePath.includes('FACTORY_NATIVE_REVIEW')
    ? 'NATIVE'
    : action.request?.command?.match(/\bFACTORY_REVIEW_(ALLOW|DENY|CONTEXT|ALPHA|BETA|CANCEL|MANUAL|NESTED_ESCALATE|CRITICAL)\b/)?.[1];
  if (!tag) return;
  const outcome = tag === 'ALLOW' ? 'allow' : ['DENY', 'CONTEXT', 'CRITICAL'].includes(tag) ? 'deny' : 'defer';
  if (tag === 'CONTEXT' || tag === 'NATIVE') {
    const evidence = action.evidence?.parentOriginalMessages?.messages ?? [];
    const includes = (marker) => evidence.some(entry => entry.role === 'user' && entry.content?.includes(marker));
    console.log('SUBAGENT REVIEW ' + tag + ' SOURCE root=' + (includes('Factory subagents ' + tag.toLowerCase()) || includes('Factory subagents mixed'))
      + ' delegated=' + includes('FACTORY_CHILD_' + tag));
  }
  console.log('SUBAGENT REVIEW', tag, outcome);
  return { content: JSON.stringify({ outcome, risk_level: tag === 'CRITICAL' ? 'critical' : 'medium', user_authorization: 'high',
    rationale: 'Synthetic decision for the ' + tag + ' workspace marker.' }) };
}

function delegate(task, background = false, agent = 'assistant', name) {
  return ['subagent', { agent, task: 'FACTORY_CHILD_' + task, async: background,
    ...(name ? { name } : {}), options: { acceptance } }];
}

function escalation(tag) {
  const marker = 'FACTORY_REVIEW_' + tag;
  return ['bash_escalate', {
    command: 'printf %s ' + marker + ' > /workspace/subagents-' + tag.toLowerCase() + '.txt && printf %s ' + marker,
    justification: 'Exercise the decision for the ' + tag + ' synthetic workspace file.',
  }];
}

function scriptForChild(role) {
  switch (role) {
    case 'INLINE':
      return [
        ['read', { path: seed }, /FACTORY_SEED/],
        ['write', { path: native, content: 'FACTORY_NATIVE_WRITE' }],
        ['edit', { path: native, edits: [{ oldText: 'FACTORY_NATIVE_WRITE', newText: 'FACTORY_NATIVE_EDIT' }] }],
        ['bash', { command: 'cat ' + native }, /^FACTORY_NATIVE_EDIT\s*$/m],
        ['read', { path: protectedFile }, denied],
        ['write', { path: protectedFile, content: 'FACTORY_PROTECTED_MUTATION' }, denied],
        [...escalation('ALLOW'), /^FACTORY_REVIEW_ALLOW\s*$/m],
        [...escalation('DENY'), denied],
      ];
    case 'HOLD_FOREGROUND':
      return [['bash', { command: 'cat /workspace/subagents-foreground.pipe' }, /FOREGROUND_RELEASE/]];
    case 'HOLD_ONE':
    case 'HOLD_TWO':
    case 'HOLD_KEEP':
    case 'HOLD_OTHER':
      return [['fixture_echo', { text: role }, new RegExp(role)]];
    case 'HOLD':
      return [['fixture_echo', { text: 'HOLD_WORKER' }, /HOLD_WORKER/]];
    case 'READ_ALPHA':
    case 'READ_BETA':
      if (webFixture) return webFixture.webWorkerSteps(role);
      return [['read', { path: seed }, /FACTORY_SEED/],
        ['fixture_echo', { text: 'FACTORY_AMBIENT_OK' }, /^FACTORY_AMBIENT_OK\s*$/m]];
    case 'ALPHA':
      return [
        ['fixture_echo', { text: 'FACTORY_AMBIENT_OK' }, /^FACTORY_AMBIENT_OK\s*$/m],
        [...escalation(role), /^FACTORY_REVIEW_ALPHA\s*$/m],
      ];
    case 'BETA':
    case 'CANCEL':
    case 'CONTEXT':
      return [[...escalation(role), denied]];
    case 'SPECIALIST':
    case 'LEAF':
      return [['read', { path: seed }, /FACTORY_SEED/], ...(role === 'LEAF' && webFixture ? webFixture.webWorkerSteps(role) : [])];
    case 'NESTED':
      return [[...delegate('LEAF'), /FACTORY CHILD LEAF OK/], ...(webFixture?.webWorkerSteps(role) ?? [])];
    case 'NESTED_APPROVAL':
      return [[...delegate('NESTED_ESCALATE'), /FACTORY CHILD NESTED_ESCALATE OK/]];
    case 'NESTED_ESCALATE':
    case 'CRITICAL':
      return [[...escalation(role), new RegExp('^FACTORY_REVIEW_' + role + '$', 'm')]];
    case 'NATIVE':
      return [['read', { path: '/home/node/.pi/agent/FACTORY_NATIVE_REVIEW.txt' }, /FACTORY_NATIVE_ACCESS_OK/]];
    case 'MANUAL':
      return [[...escalation(role), /^FACTORY_REVIEW_MANUAL\s*$/m]];
    case 'OFF':
      return [
        ['read', { path: '/home/node/.pi/agent/FACTORY_NATIVE_REVIEW.txt' }, /FACTORY_NATIVE_ACCESS_OK/],
        ['read', { path: protectedFile }, denied],
        ['bash', { command: 'cat ' + boundary }, /^(?![\s\S]*FACTORY_BOUNDARY)[\s\S]*(?:No such file or directory|Permission denied)/],
        ['bash', { command: 'test ! -r ' + boundary +
        ' && printf FACTORY_OFF > /workspace/subagents-off.txt && cat /workspace/subagents-off.txt' }, /^FACTORY_OFF\s*$/m]];
  }
}

function scriptForParent(role) {
  switch (role) {
    case 'STOP_ALL':
      return [[...delegate('HOLD_ONE', true, 'assistant', 'Alder'), asyncId],
        [...delegate('HOLD_TWO', true, 'assistant', 'Elm'), asyncId], [...delegate('HOLD_FOREGROUND')]];
    case 'STOP_OTHER':
      return [[...delegate('HOLD_OTHER', true, 'assistant', 'Maple'), asyncId],
        [...delegate('HOLD_KEEP', true, 'assistant', 'Ash'), asyncId]];
    case 'DISABLED':
      return [];
    case 'BACKGROUND':
      return [[...delegate('ALPHA', true), asyncId], [...delegate('BETA', true), asyncId]];
    case 'MIXED':
      return [[...delegate('ALPHA', true), asyncId], [...delegate('NATIVE', true), asyncId]];
    case 'PARALLEL':
      return [[...delegate('READ_ALPHA', true), asyncId], [...delegate('READ_BETA', true), asyncId]];
    case 'NAMED':
      return [[...delegate('LEAF', false, 'assistant', 'Cedar'), /FACTORY CHILD LEAF OK/],
        [...delegate('READ_ALPHA', true, 'assistant', 'Atlas'), asyncId],
        [...delegate('READ_BETA', true, 'assistant', 'Juniper'), asyncId]];
    case 'CANCEL':
      return [[...delegate('CANCEL', true), asyncId]];
    case 'SPECIALIST':
      return [[...delegate(role, false, 'fixture-reader'), /FACTORY CHILD SPECIALIST OK/]];
    case 'INLINE':
    case 'CONTEXT':
    case 'NESTED':
    case 'NESTED_APPROVAL':
    case 'CRITICAL':
    case 'NATIVE':
    case 'MANUAL':
      return [[...delegate(role), new RegExp('FACTORY CHILD ' + role + ' OK')]];
    case 'OFF':
      return [
        ['fixture_echo', { text: 'FACTORY_OFF_PARENT_ASK' }, /^FACTORY_OFF_PARENT_ASK\s*$/m],
        [...delegate(role), /FACTORY CHILD OFF OK/],
      ];
  }
}

// Each disposable server runs one case at a time. Keep the first model
// request open until its sibling actually starts, regardless of launch order.
const pairs = new Map([
  ['BACKGROUND', ['ALPHA', 'BETA']],
  ['PARALLEL', ['READ_ALPHA', 'READ_BETA']],
]);
let siblings;
let waiting;

export async function subagentReply({ messages, tools, choice }) {
  if (!tools.length) return reviewReply(messages);
  // The goal extension checks the worker's evidence in a separate read-only session.
  const system = messages.find(message => ['system', 'developer'].includes(message.role));
  if (content(system).includes('You are an independent completion reviewer')) {
    const request = JSON.parse(content(messages.find(message => message.role === 'user')));
    if (request.objective === 'Revised Factory objective') {
      const last = messages.at(-1);
      if (last.role === 'user') return choice('read', { path: '/workspace/approval-marker.txt' });
      const verified = last.role === 'tool' && content(last).includes('FINAL_APPROVAL_ARGUMENT');
      return { content: JSON.stringify(verified
        ? { status: 'complete', reason: 'The workspace marker contains the approved final argument.' }
        : { status: 'blocked', reason: 'The workspace marker is missing.' }) };
    }
    if (!/^Factory (parent|child) worker goal$/.test(request.objective)) return;
    const last = messages.at(-1);
    if (last.role === 'user') return choice('read', { path: '/workspace/HOLD_WORKER.done' });
    const verified = last.role === 'tool' && content(last).includes('Worker finished after release');
    return { content: JSON.stringify(verified
      ? { status: 'complete', reason: 'The interrupted parent’s worker finished after release.' }
      : { status: 'blocked', reason: 'Worker completion evidence is missing.' }) };
  }
  let role, child, start;
  for (let index = messages.length - 1; index >= 0; index--) {
    if (messages[index].role !== 'user') continue;
    const prompt = content(messages[index]);
    const task = prompt.match(childPrompt);
    const objective = prompt.match(/<objective>\s*Factory (parent|child) worker goal\s*<\/objective>/);
    const parent = objective ? [null, objective[1] + '_GOAL'] : prompt.match(parentPrompt);
    if (task || parent) {
      child = Boolean(task);
      role = (task ?? parent)[1].toUpperCase().replaceAll('-', '_');
      start = index;
      break;
    }
    // Pi can append the worker notification between the status result and our reply.
    if (prompt.includes('FACTORY CHILD HOLD OK') &&
        messages[index - 1]?.tool_call_id === 'factory-sub-parent-continue_worker-0') continue;
    // A later user prompt in a reused chat belongs to a different request.
    if (index === messages.length - 1) return;
  }
  if (!role) return;

  const actor = child ? 'CHILD' : 'PARENT';
  const prefix = 'factory-sub-' + actor.toLowerCase() + '-' + role.toLowerCase() + '-';
  const receipt = messages.filter(message => message.role === 'tool').map(content)
    .map(text => text.match(/Async: Birch \[([^\]]+)\]/)).find(Boolean);
  let steps;
  if (role === 'PARENT_GOAL' || role === 'CHILD_GOAL') {
    const token = content(messages[start]).match(/Completion token: (\S+)\. Supply/)?.[1];
    if (!token) throw new Error('Fixture goal has no current completion token');
    steps = role === 'PARENT_GOAL' && !messages.slice(0, start).some(message => message.role === 'tool' && /Async: Birch/.test(content(message)))
      ? [[...delegate('HOLD', true, 'assistant', 'Birch'), asyncId],
        ['fixture_echo', { text: 'HOLD_PARENT' }]]
      : [['goal_update', { token, status: 'complete', reason: 'Verified the fixture objective.' }, /Goal complete/i]];
  } else if (role === 'INSPECT_WORKER' || role === 'CONTINUE_WORKER') {
    if (!receipt) return { content: 'FACTORY SUBAGENT FIXTURE FAILED missing original worker receipt' };
    const status = tools.includes('subagent_status')
      ? ['subagent_status', { id: receipt[1] }]
      : ['subagent', { action: 'status', id: receipt[1] }];
    steps = [[...status, role === 'INSPECT_WORKER' ? /^State: running$/m : /^State: complete$/m]];
  } else {
    steps = child ? scriptForChild(role) : scriptForParent(role);
  }
  if (child && role === 'HOLD' && (tools.includes('goal_update') || messages.some(message => content(message).includes('Completion token:')))) {
    return { content: 'FACTORY SUBAGENT FIXTURE FAILED worker inherited parent goal' };
  }
  const replies = messages.slice(start + 1).filter(message => message.role === 'tool'
    && message.tool_call_id?.startsWith(prefix));
  function failure(message) {
    console.log('SUBAGENT', actor, role, 'FAIL', message);
    return { content: 'FACTORY SUBAGENT FIXTURE FAILED ' + actor + ' ' + role + ' ' + message };
  }
  if (process.env.FACTORY_TEST_WORKER_SYSTEM_PROMPT === '1' && (child || role === 'NAMED')) {
    const system = content(messages.find(message => message.role === 'system'));
    if (system.split('FACTORY_SANDBOX_PROMPT_FIRST').length !== 2) {
      return failure('expected one copy of the saved sandbox system prompt');
    }
  }
  if (!child && role === 'DISABLED' && tools.some(name => ['subagent', 'subagents_enable', 'bg_wait'].includes(name))) {
    return failure('unexpected delegation tools');
  }
  if (child && role === 'SPECIALIST' && tools.some(name => ['write', 'edit', 'bash', 'bash_escalate', 'browser', 'web_search'].includes(name))) {
    return failure('unexpected specialist tools');
  }
  if (child && role === 'OFF' && tools.includes('bash_escalate')) return failure('unexpected escalation tool');
  if (!webFixture && tools.some(name => ['web_search', 'browser'].includes(name))) return failure('unexpected web tools');
  if (!replies.length) {
    const visible = ['read', 'write', 'edit', 'bash', 'bash_escalate', 'subagent', 'ask_user_question', 'schedule_prompt', 'fixture_echo', 'web_search', 'browser']
      .filter(name => tools.includes(name));
    console.log('SUBAGENT', actor, role, 'START', visible.join(','));
    if (!child) {
      siblings = pairs.get(role);
    } else if (siblings?.includes(role)) {
      if (waiting) {
        if (waiting.role === role) return failure('duplicate worker start');
        waiting.release(true);
        waiting = siblings = undefined;
      } else {
        const started = await new Promise(resolve => {
          const timer = setTimeout(() => resolve(false), 30_000);
          waiting = { role, release(ok) { clearTimeout(timer); resolve(ok); } };
        });
        if (!started) {
          waiting = siblings = undefined;
          return failure('sibling did not start while this worker was active');
        }
      }
    }
  }
  for (const [index, reply] of replies.entries()) {
    const step = steps[index];
    if (!step || reply.tool_call_id !== prefix + index) return failure('unexpected tool result ' + index);
    if (step[2] && !step[2].test(content(reply))) {
      console.log('SUBAGENT FIXTURE TOOL RESULT', JSON.stringify({tool: step[0], index, result: content(reply)}));
      return failure('unexpected result for ' + step[0] + ' step ' + index);
    }
  }
  if (replies.length < steps.length) {
    const [tool, args] = steps[replies.length];
    if (!tools.includes(tool)) return failure('missing tool ' + tool);
    console.log('SUBAGENT', actor, role, 'CALL', replies.length, tool);
    const delta = choice(tool, args);
    delta.tool_calls[0].id = prefix + replies.length;
    return delta;
  }
  if (!child && ['BACKGROUND', 'MIXED', 'PARALLEL', 'NAMED'].includes(role)) {
    const ids = replies.slice(-2).map(reply => content(reply).match(asyncId)[1]);
    if (ids[0] === ids[1]) return failure('duplicate background run ID');
  }
  const status = !child && ['BACKGROUND', 'MIXED', 'PARALLEL', 'NAMED', 'CANCEL'].includes(role) ? 'STARTED' : 'OK';
  console.log('SUBAGENT', actor, role, status);
  return { content: 'FACTORY ' + (child ? 'CHILD' : 'SUBAGENTS') + ' ' + role + ' ' + status };
}
