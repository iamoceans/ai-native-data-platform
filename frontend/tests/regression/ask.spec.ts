import { test, expect, type Page } from '@playwright/test';

test.use({ locale: "zh-CN" });

async function fixture(page: Page, options: { startAt?: string } = {}) {
 const pageErrors: string[] = [];
 page.on('pageerror', error => pageErrors.push(error.message));
 page.on('close', () => expect(pageErrors).toEqual([]));
 const scope = { metric_key: 'revenue', baseline_start: '2026-09-01', baseline_end: '2026-09-07', current_start: '2026-09-08', current_end: '2026-09-14', dimensions: ['platform'], filters: { platform: 'ios' }, data_complete_state: 'complete' };
 const sessions: Record<string, any> = {
  first: { id: 'first', title: 'first', context_version: 1, active_turn_id: null, resolved_context: scope, skill_config: {}, updated_at: '2026-10-14' },
  second: { id: 'second', title: 'second', context_version: 5, active_turn_id: null, resolved_context: { ...scope, metric_key: 'clicks', dimensions: ['region'] }, skill_config: {}, updated_at: '2026-10-14' },
 };
 const turns: any[] = []; const patches: any[] = [];
 const control: { rejectBinding: boolean; turnDelay: number; bindingDelay: number; rejectTurn: boolean; conversationalDisabled: boolean; rejectAnalysis: boolean; analysisDelay: number; messages: any[] } = { rejectBinding: false, turnDelay: 0, bindingDelay: 0, rejectTurn: false, conversationalDisabled: false, rejectAnalysis: false, analysisDelay: 0, messages: [] };
 const analyses: any[] = [];
 const analysisKeys: string[] = [];
 await page.context().route('**/api/v1/**', async route => {
  const path = new URL(route.request().url()).pathname;
  let body: any = { items: [] };
  if (path.endsWith('/auth/me')) body = { username: 'test', roles: [], capabilities: [] };
  if (path.endsWith('/metrics')) body = { items: ['revenue', 'clicks'].map(metric_key => ({ metric_key, name: metric_key, allowed_dimensions: ['platform','region'] })) };
  if (path.endsWith('/skills')) body = { items: [{ id:'upload', slug:'personal', source:'upload', enabled:true, archived_at:null, latest_version:{ id:'v2', version:2 }, versions:[{id:'v1',version:1},{id:'v2',version:2}] }] };
  if (path.endsWith('/sessions') && route.request().method() === 'POST') {
   const created = { id: 'created', title: route.request().postDataJSON().title, context_version: 0, active_turn_id: null, resolved_context: {}, skill_config: {}, updated_at: '2026-10-16' };
   sessions.created = created;
   body = created;
  } else if (path.endsWith('/sessions')) body = { items: Object.values(sessions) };
  if (path.endsWith('/messages')) body = { items: control.messages };
  const match = path.match(/sessions\/([a-z-]+)$/);
  if (match && sessions[match[1]]) {
   const session = sessions[match[1]];
   if (route.request().method() === 'PATCH' && control.bindingDelay) await new Promise(resolve => setTimeout(resolve, control.bindingDelay));
   if (route.request().method() === 'PATCH' && control.rejectBinding) { await route.fulfill({status:409,json:{error:{code:'CONTEXT_VERSION_CONFLICT',message:'会话已更新，请重试',retryable:true,details:{}}}}); return; }
   if (route.request().method() === 'PATCH') { const patch = route.request().postDataJSON(); patches.push(patch); session.skill_config = patch.skill_config; session.context_version++; }
   body = session;
  }
  if (path.endsWith('/turns') && route.request().method() === 'POST') {
   turns.push(route.request().postDataJSON());
   if (control.rejectTurn || control.conversationalDisabled) {
    if (control.turnDelay) await new Promise(resolve => setTimeout(resolve, control.turnDelay));
    await route.fulfill({status:control.conversationalDisabled ? 503 : 409,json:{error:{code:control.conversationalDisabled ? 'CONVERSATIONAL_DISABLED' : 'CONTEXT_VERSION_CONFLICT',message:'原会话请求失败',retryable:false,details:{}}}});
    return;
   }
   // Resolve asynchronously after the mutation has reset the draft from old context.
   setTimeout(() => { sessions.first.resolved_context = { ...scope, current_start:'2026-09-15', current_end:'2026-09-21', dimensions:['region'], filters:{region:'SG'} }; sessions.first.context_version = 2; sessions.first.active_turn_id = null; }, 200);
   sessions.first.active_turn_id = 'turn';
   body = { id:'turn', status:'RESOLVING', session_id:'first', created_at:'2026-10-14' };
   if (control.turnDelay) await new Promise(resolve => setTimeout(resolve, control.turnDelay));
  }
  if (path.endsWith('/turns/turn')) body = { id:'turn', status:'RESOLVING', session_id:'first', created_at:'2026-10-14' };
  if (path.endsWith('/analyses') && route.request().method() === 'POST') { analyses.push(route.request().postDataJSON()); analysisKeys.push(route.request().headers()['idempotency-key']); if (control.analysisDelay) await new Promise(resolve => setTimeout(resolve, control.analysisDelay)); if (control.rejectAnalysis) { await route.fulfill({status:503,json:{error:{code:'SERVICE_NOT_READY',message:'analysis unavailable',retryable:true,details:{}}}}); return; } body = {analysis_id:'legacy'}; }
  if (path.endsWith('/analyses/legacy')) body = {analysis_id:'legacy',status:'QUEUED',steps:[],state:{},question:'legacy analysis',checkpoint_version:0,policy_revision:1,final_report:null};
  if (path.endsWith('/events')) { await route.fulfill({ status:200, contentType:'text/event-stream', body:'' }); return; }
  await route.fulfill({ json:body });
 });
 await page.goto(options.startAt ?? '/ask/first');
 if (options.startAt !== '/ask') await expect(page.getByTestId('scope-current-start')).toHaveValue('2026-09-08');
 return { turns, patches, sessions, control, analyses, analysisKeys };
}

test('opens a conversation for the question typed on the landing page', async ({page}) => {
 // No session in the URL: the composer used to accept text with a permanently
 // disabled send button, so nothing could be asked at all.
 const { turns, sessions } = await fixture(page, { startAt: '/ask' });
 await expect(page.getByTestId('conversation-empty')).toContainText('直接提问');
 await page.getByTestId('conversation-input').fill('ads 层都有哪些数据？');
 await expect(page.getByTestId('conversation-send')).toBeEnabled();
 await page.getByTestId('conversation-send').click();
 await expect(page).toHaveURL(/\/ask\/created$/);
 await expect.poll(() => turns.length).toBe(1);
 expect(turns[0].text).toBe('ads 层都有哪些数据？');
 expect(sessions.created.title).toBe('ads 层都有哪些数据？');
 expect(turns[0].expected_context_version).toBe(0);
});

test('renders the registry a help reply carries', async ({page}) => {
 const { control } = await fixture(page);
 control.messages = [{
  id: 'm1', role: 'assistant', created_at: '2026-10-16T00:00:00Z', sequence: 2, turn_id: null, content_schema_version: 1,
  content: { kind: 'help', text: '我可以对已登记的指标做受治理的对比分析。', metrics: [{ metric_key: 'ads_revenue', name: '广告收入', unit: 'USD', dimensions: ['country', 'platform'] }] },
 }];
 await page.reload();
 await expect(page.getByTestId('message-help')).toContainText('我可以对已登记的指标');
 await expect(page.getByTestId('message-metrics').locator('li')).toHaveCount(1);
 await expect(page.getByTestId('message-metrics')).toContainText('广告收入');
 await expect(page.getByTestId('message-metrics')).toContainText('country');
});

test('a report without claims states why instead of showing an empty message', async ({page}) => {
 const { control } = await fixture(page);
 control.messages = [{
  id: 'm2', role: 'assistant', created_at: '2026-10-16T00:00:00Z', sequence: 2, turn_id: null, content_schema_version: 1,
  content: { kind: 'analysis_result', analysis_id: 'legacy', status: 'PARTIAL', partial: true, claims: [], limitations: ['数据完整性未验证：仅报告观测到的变化，未做归因结论'] },
 }];
 await page.reload();
 await expect(page.getByTestId('result-no-claims')).toContainText('数据完整性未验证');
 await expect(page.getByTestId('result-claims')).toHaveCount(0);
});

test('inherits asynchronously resolved scope and resets edits when switching sessions', async ({page}) => {
 const { turns } = await fixture(page);
 await page.getByTestId('conversation-input').fill('next week');
 await page.getByTestId('conversation-send').click();
 await expect(page.getByTestId('scope-current-start')).toHaveValue('2026-09-15');
 await expect(page.getByTestId('scope-filters')).toHaveValue('region=SG');
 await page.getByTestId('conversation-input').fill('follow up');
 await expect(page.getByTestId('conversation-send')).toBeEnabled();
 await page.getByTestId('conversation-send').click();
 expect(turns[1].scope_patch).toBeNull();
 expect(turns[1].expected_context_version).toBe(2);
 await page.getByTestId('scope-current-start').fill('2026-10-01');
 await page.getByTestId('session-second').click();
 await expect(page.getByTestId('scope-metric')).toHaveValue('clicks');
 await expect(page.getByTestId('scope-current-start')).toHaveValue('2026-09-08');
});

test('allows typing a complete filter, rejects malformed input, and clears explicitly', async ({page}) => {
 const { turns } = await fixture(page);
 const filters = page.getByTestId('scope-filters');
 await filters.fill('');
 await filters.pressSequentially('platform=android');
 await expect(filters).toHaveValue('platform=android');
 await page.getByTestId('conversation-input').fill('analyze');
 await page.getByTestId('conversation-send').click();
 await expect.poll(() => turns.length).toBe(1);
 expect(turns[0].scope_patch.filters).toEqual({ platform:'android' });
 // Request capture precedes the response and the fixture's asynchronous turn
 // completion. Wait for that confirmed scope before composing the next turn.
 await expect(page.getByTestId('scope-current-start')).toHaveValue('2026-09-15');
 await expect(page.getByTestId('conversation-input')).toBeEnabled();
 await page.getByTestId('conversation-input').fill('bad filter');
 await expect(page.getByTestId('conversation-send')).toBeEnabled();
 await filters.fill('platform=');
 await page.getByTestId('conversation-input').fill('bad filter');
 await page.getByTestId('conversation-send').click();
 await expect(page.getByTestId('conversation-error')).toContainText('筛选');
 expect(turns).toHaveLength(1);
 await filters.fill('');
 await page.getByTestId('conversation-send').click();
 await expect.poll(() => turns.length).toBe(2);
 expect(turns[1].scope_patch.clear).toEqual(['filters']);
});

test('loads enabled uploaded skill manually and binds immutable old version for automatic recall', async ({page}) => {
 const { turns, patches } = await fixture(page);
 await page.getByTestId('skill-mode').selectOption('manual');
 await page.getByTestId('skill-pick-v1').check();
 await page.getByTestId('conversation-input').fill('manual');
 await page.getByTestId('conversation-send').click();
 await expect.poll(() => turns.length).toBe(1);
 expect(turns[0].skill_selection).toEqual({ mode:'manual', version_ids:['v1'] });
 await expect(page.getByTestId('conversation-stop')).toHaveCount(0);
 await page.getByTestId('skill-mode').selectOption('auto');
 await page.getByTestId('skill-bind').click();
 await expect.poll(() => patches.length).toBe(1);
 expect(patches[0]).toEqual({ expected_context_version:2, skill_config:{mode:'auto',version_ids:['v1']} });
 await page.reload();
 await expect(page.getByTestId('skill-pick-v1')).toBeChecked();
 await expect(page.getByTestId('skill-mode')).toHaveValue('auto');
});


test('keeps user edits while untouched fields follow async scope updates', async ({page}) => {
 const { turns } = await fixture(page);
 await page.getByTestId('conversation-input').fill('next week');
 await page.getByTestId('conversation-send').click();
 await expect(page.getByTestId('conversation-input')).toHaveValue('');
 await page.getByTestId('scope-baseline-start').fill('2026-08-01');
 await expect(page.getByTestId('scope-current-start')).toHaveValue('2026-09-15');
 await expect(page.getByTestId('scope-baseline-start')).toHaveValue('2026-08-01');
 await page.getByTestId('conversation-input').fill('continue');
 await page.getByTestId('conversation-send').click();
 await expect.poll(() => turns.length).toBe(2);
 expect(turns[1].scope_patch).toEqual({baseline_start:'2026-08-01'});
});

for (const input of ['platform=', 'platform', 'platform=android,', 'platform=ios,platform=android', 'platform=android=other']) {
 test('blocks malformed filter: ' + input, async ({page}) => {
  const { turns } = await fixture(page);
  await page.getByTestId('scope-filters').fill(input);
  await page.getByTestId('conversation-input').fill('analyze');
  await expect(page.getByRole('alert')).toContainText('筛选');
  await page.getByTestId('conversation-send').click();
  await expect(page.getByTestId('conversation-error')).toContainText('INVALID_SCOPE');
  expect(turns).toHaveLength(0);
 });
}

test('reports optimistic binding conflict without replacing the selected fixed version', async ({page}) => {
 const { patches, control } = await fixture(page);
 await page.getByTestId('skill-pick-v1').check();
 control.rejectBinding = true;
 await page.getByTestId('skill-bind').click();
 await expect(page.getByTestId('conversation-error')).toContainText('CONTEXT_VERSION_CONFLICT');
 expect(patches).toHaveLength(0);
 await expect(page.getByTestId('skill-pick-v1')).toBeChecked();
 control.rejectBinding = false;
 await page.getByTestId('skill-bind').click();
 await expect.poll(() => patches.length).toBe(1);
 expect(patches[0].skill_config.version_ids).toEqual(['v1']);
});


test('completion of a send in another session does not erase the current draft', async ({page}) => {
 const { control } = await fixture(page);
 control.turnDelay = 1200;
 await page.getByTestId('conversation-input').fill('first question');
 await page.getByTestId('conversation-send').click();
 await page.getByTestId('session-second').click();
 await expect(page.getByTestId('scope-metric')).toHaveValue('clicks');
 await page.getByTestId('scope-baseline-start').fill('2026-08-01');
 // The composer becomes available when the earlier mutation completes.
 await expect(page.getByTestId('conversation-input')).toBeEnabled();
 await expect(page.getByTestId('scope-baseline-start')).toHaveValue('2026-08-01');
});

for (const kind of ['send', 'binding'] as const) {
 test('late ' + kind + ' failure stays with its originating session', async ({page}) => {
  const { control } = await fixture(page);
  if (kind === 'send') {
   control.rejectTurn = true;
   control.turnDelay = 1200;
   await page.getByTestId('conversation-input').fill('first question');
   await page.getByTestId('conversation-send').click();
  } else {
   control.rejectBinding = true;
   control.bindingDelay = 1200;
   await page.getByTestId('skill-bind').click();
  }
  await page.getByTestId('session-second').click();
  await expect(page.getByTestId('scope-metric')).toHaveValue('clicks');
  await expect(page.getByTestId('skill-mode')).toBeEnabled();
  await expect(page.getByTestId('conversation-error')).toHaveCount(0);
 });
}

for (const completeness of ['unknown', 'incomplete', 'complete']) {
 test('one-shot analysis preserves completeness ' + completeness, async ({page}) => {
  const {control, analyses} = await fixture(page);
  control.conversationalDisabled = true;
  await page.getByTestId('scope-completeness').selectOption(completeness);
  await page.getByTestId('conversation-input').fill('compare');
  await page.getByTestId('conversation-send').click();
  await expect.poll(() => analyses.length).toBe(1);
  expect(analyses[0].context).toMatchObject({
   completeness, data_complete: completeness === 'complete',
  });
 });
}

test('legacy fallback submits the same explicit filters', async ({page}) => {
 const { control, analyses } = await fixture(page);
 control.conversationalDisabled = true;
 await page.getByTestId('scope-filters').fill('platform=android');
 await page.getByTestId('conversation-input').fill('legacy analysis');
 await page.getByTestId('conversation-send').click();
 await expect.poll(() => analyses.length).toBe(1);
 expect(analyses[0].context.filters).toEqual({platform:'android'});
});

test('reverting a user edit resumes following confirmed context', async ({page}) => {
 const { turns } = await fixture(page);
 await page.getByTestId('conversation-input').fill('next week');
 await page.getByTestId('conversation-send').click();
 await expect(page.getByTestId('conversation-input')).toHaveValue('');
 await page.getByTestId('scope-current-start').fill('2026-08-01');
 await page.getByTestId('scope-current-start').fill('2026-09-08');
 await expect(page.getByTestId('scope-current-start')).toHaveValue('2026-09-15');
 await page.getByTestId('conversation-input').fill('continue');
 await page.getByTestId('conversation-send').click();
 await expect.poll(() => turns.length).toBe(2);
 expect(turns[1].scope_patch).toBeNull();
});

for (const reject of [false, true]) {
 test('disabled fallback sends once even after rerenders: reject=' + reject, async ({page}) => {
  const { control, analyses, analysisKeys } = await fixture(page);
  control.conversationalDisabled = true;
  control.rejectAnalysis = reject;
  control.analysisDelay = 200;
  await page.getByTestId('conversation-input').fill('fallback');
  await page.getByTestId('conversation-send').click();
  await expect.poll(() => analyses.length).toBe(1);
  if (reject) {
   await expect(page.getByTestId('conversation-error')).toContainText('SERVICE_NOT_READY');
   await page.getByTestId('conversation-input').fill('new text triggers render');
   await page.getByTestId('scope-baseline-start').fill('2026-08-01');
  } else {
   await expect(page).toHaveURL(/analyses.*legacy$/);
  }
  await page.waitForTimeout(700);
  expect(analyses).toHaveLength(1);
  expect(analysisKeys[0]).toMatch(/^[0-9a-f-]{36}$/);
 });
}


test('disabled fallback retains the sent scope while the user edits pending scope', async ({page}) => {
 const { control, analyses } = await fixture(page);
 control.conversationalDisabled = true;
 control.turnDelay = 900;
 await page.getByTestId('scope-filters').fill('platform=android');
 await page.getByTestId('conversation-input').fill('original question');
 await page.getByTestId('conversation-send').click();
 await page.getByTestId('scope-filters').fill('platform=ios');
 await page.getByTestId('scope-baseline-start').fill('2026-08-01');
 await expect.poll(() => analyses.length).toBe(1);
 expect(analyses[0].question).toBe('original question');
 expect(analyses[0].context.filters).toEqual({platform:'android'});
 expect(analyses[0].context.baseline_start).toBe('2026-09-01');
});

test('keeps skill chips and their checkboxes on one row', async ({page}) => {
 await fixture(page);
 // A chip is a <label>; the global column default used to stack its checkbox
 // above the skill name, leaving a tall pill with a floating box.
 const chips = await page.locator('.conversation-side .chip').evaluateAll(nodes => nodes.map(el => {
  const box = el.getBoundingClientRect();
  const input = el.querySelector('input')!.getBoundingClientRect();
  return {
   direction: getComputedStyle(el).flexDirection,
   height: +box.height.toFixed(1),
   offset: +Math.abs((input.top + input.height / 2) - (box.top + box.height / 2)).toFixed(1),
  };
 }));
 expect(chips.length).toBeGreaterThan(0);
 for (const chip of chips) {
  expect(chip.direction).toBe('row');
  expect(chip.height).toBeLessThan(30);
  expect(chip.offset).toBeLessThan(3);
 }
 // Both chip kinds are on screen: scope dimensions and picked skill versions.
 const labels = await page.locator('.conversation-side .chip').allInnerTexts();
 expect(labels.some(text => text.includes('platform'))).toBe(true);
 expect(labels.some(text => text.includes('v1'))).toBe(true);
});
