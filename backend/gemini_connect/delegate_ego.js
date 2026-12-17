// 由 ego-browser nodejs 从标准输入执行。参数仅含触发指令，不含任务正文或租约。
// Only on an already-sent, agent-owned task page. A persistent grant requires
// the owner's explicit preference in addition to the per-project tool checks.
function confirmTool({project, connector, taskId, tools, chatUrl, expires, seen, preferAlways}) {
  if (window !== window.top || location.origin !== 'https://gemini.google.com' ||
      location.href !== chatUrl || !/^\/(u\/\d+\/)?app\/[\w-]+\/?$/.test(location.pathname) ||
      !(Date.now() < expires) || !tools.length ||
      document.querySelector('dialog[open],[role="dialog"],[role="alertdialog"],[aria-modal="true"]')) return null;
  const norm = x => (x || '').normalize('NFKC').replace(/[\u200b-\u200d\ufeff]/g,'')
    .replace(/\s+/g,' ').trim();
  const visible = e => {
    if (!e.isConnected || e.closest('[hidden],[inert],[aria-hidden="true"]')) return false;
    const r = e.getBoundingClientRect(), style = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && style.visibility !== 'hidden' &&
      style.display !== 'none' && style.opacity !== '0';
  };
  const text = e => norm(e.innerText || e.getAttribute('aria-label'));
  const last = [...document.querySelectorAll('user-query,[data-message-author-role="user"]')].filter(visible).at(-1);
  if (!last || !text(last).includes('get_pending_task') || !text(last).includes('task_id="' + taskId + '"') ||
      !text(last).includes('project="' + project + '"')) return null;
  const cards = [...document.querySelectorAll('remy-confirmation-card-v2,remy-confirmation-card')];
  const choices = cards.map((el, index) => {
    if (!visible(el)) return null;
    const buttons = [...el.querySelectorAll('button,[role="button"]')].filter(visible);
    const enabled = buttons.filter(b => !b.disabled && b.getAttribute('aria-disabled') !== 'true');
    const once = enabled.filter(b => /^(allow once|allow this time|允许一次|仅允许一次|允许此次操作)$/i.test(text(b)));
    const always = enabled.filter(b => /^(always allow|始终允许|一律允许)$/i.test(text(b)));
    const deny = enabled.filter(b => /^(don['’]t allow|do not allow|deny|不允许|拒绝)$/i.test(text(b)));
    if (!once.length && !always.length && !deny.length) return null;
    return {el, index, buttons, once, always, deny};
  }).filter(Boolean);
  if (choices.length !== 1) return null;
  const {el, index, buttons, once, always, deny} = choices[0];
  if (once.length > 1 || always.length > 1 || deny.length !== 1) return null;
  const persistent = preferAlways === true && always.length === 1;
  const button = persistent ? always[0] : once[0];
  if (!button) return null;
  const headings = [...el.querySelectorAll('h1,h2,h3,h4')].filter(visible);
  if (headings.length !== 1 || text(headings[0]) !== norm(connector)) return null;
  const titles = buttons.map(b => text(b).match(/^(?:let gemini use |(?:要)?允许\s*gemini\s*使用\s*|让\s*gemini\s*使用\s*)[“"‘]?([a-z_ ]+)[”"’]?\s*(?:吗)?\?$/i))
    .filter(Boolean);
  if (titles.length !== 1) return null;
  const tool = titles[0][1].trim().toLowerCase().replace(/\s+/g, '_');
  const key = index + ':' + tool;
  if (!tools.includes(tool) || seen.includes(key) || !visible(button) || Date.now() >= expires) return null;
  button.click();
  return {tool, key, choice: persistent ? 'always' : 'once'};
}

async function run(input) {
  const { session, action, connector, prompt, taskId, mode, probe } = input;
  let stage = 'ego_space_unavailable';
  let space;
  let handBack = false;
  try {
    if (action === 'return_after_report' && !session) return {error: stage};
    const handle = session || input.opened;
    if (handle) {
      const entry = (await listTaskSpaces()).find(s => s.id === handle.spaceId);
      if (!entry || entry.name !== handle.name) return {error: stage};
      if (action === 'return_after_report' && entry.ownership === 'agentDelegatedToUser') {
        space = await takeOverTaskSpace(entry.id);
        handBack = true;
      } else if (entry.ownership === 'agent') {
        space = await taskSpace(entry.id);
      } else return {error: stage};
    } else {
      space = await taskSpace(`Gemini ${taskId}`);
    }
    const pages = await space.pages();
    const page = pages.find(p => p.label === (handle?.label ?? 'p1'));
    if (!page || page.openedBy !== 'agent') return {error: 'ego_page_unavailable'};
    if (session && await page.url() !== session.chatUrl) return {error: 'chat_mismatch'};
    if (input.opened && (pages.length !== 1 || input.opened.name !== space.name)) return {error: stage};
    if (!handle) {
      stage = 'gemini_navigation_failed';
      // The editor and approval checks below determine readiness. Waiting for
      // all page assets can time out even after the app has rendered.
      await page.goto('https://gemini.google.com/app', {waitUntil: 'domcontentloaded', timeout: 45000});
    }
    const editor = 'div.ql-editor[contenteditable="true"], rich-textarea [contenteditable="true"], div[role="textbox"][contenteditable="true"]';
    const identity = {spaceId: space.spaceId, name: space.name, label: page.label};
    const confirm = async () => {
      stage = 'send_unconfirmed';
      // Observe the original click only. A late URL never causes a second submit.
      await page.waitForFunction(sel => /\/app\/[\w-]+/.test(location.pathname) &&
        [...document.querySelectorAll(sel)].some(e => e.offsetWidth && !e.innerText.trim()), editor, {timeout: 60000});
      const chatUrl = await page.url();
      if (session && chatUrl !== session.chatUrl) return {error: 'chat_mismatch'};
      return {...identity, chatUrl};
    };
    if (action === 'confirm') return await confirm();
    const state = async () => JSON.parse(await page.evaluate(probe));
    if (action === 'return_after_report') {
      const current = await state();
      if (pages.length !== 1 || (await space.tabs()).length !== 1 || current.url !== session.chatUrl ||
          current.input_empty !== true || !current.input_ready || current.login_redirect ||
          current.approval_card || current.captcha_required || current.rate_limited) return {error: stage};
      handBack = false;
      return {returned: true};
    }
    async function blocked(s) {
      const reason = s.login_redirect ? 'login' : s.captcha_required ? 'captcha' :
        s.approval_card ? 'approval' : s.rate_limited ? 'rate_limited' : null;
      if (reason && reason !== 'rate_limited') await space.handOff();
      return reason;
    }
    if (action === 'probe') {
      const snapshot = await state();
      if (!session || snapshot.url !== session.chatUrl) return {error: 'chat_mismatch'};
      if (snapshot.approval_card && input.consent && !snapshot.login_redirect && !snapshot.captcha_required &&
          !snapshot.rate_limited && pages.length === 1 && (await space.tabs()).length === 1) {
        const clicked = await page.evaluate(confirmTool, {...input.consent, chatUrl: session.chatUrl});
        if (clicked) return {allowedTool: clicked, generating: true, idle: false};
      }
      const error = await blocked(snapshot);
      if (error) return {error};
      return {
        generating: snapshot.generating === true,
        idle: snapshot.generating === false && snapshot.input_ready === true,
        canFinish: snapshot.generating === false && snapshot.input_ready === true &&
          snapshot.input_empty === true && pages.length === 1 && (await space.tabs()).length === 1,
      };
    }

    stage = 'gemini_not_ready';
    const check = await blocked(await state());
    if (check) return {error: check};
    await page.waitForFunction(sel => Array.from(document.querySelectorAll(sel)).some(e => e.offsetWidth) &&
      !document.querySelector('button[data-test-id="stop-button"], button.stop-button'), editor, {timeout: 45000});
    const initial = await state();
    const reason = await blocked(initial);
    if (reason) return {error: reason};
    if (initial.generating || !initial.input_ready) return {error: 'busy'};
    if (!initial.input_empty) return {error: 'input_not_empty'};
    const expected = session?.chatUrl ?? initial.url;
    if (initial.url !== expected || (!session && !/^https:\/\/gemini\.google\.com\/(?:u\/\d+\/)?app\/?$/.test(initial.url)))
      return {error: 'chat_mismatch'};
    if (action === 'open') return identity;
    if (action === 'finish') {
      if (pages.length !== 1 || (await space.tabs()).length !== 1) return {error: 'unexpected_tabs'};
      if (await page.url() !== session.chatUrl) return {error: 'chat_mismatch'};
      await space.finish({keep: []});
      return {finished: true};
    }
    // 已进入任务对话时，Gemini 不再显示首页的模式切换按钮。
    if (!session && mode === 'task' && !initial.task_active) {
      const selector = 'button[aria-pressed], button.gem-segmented-button-action';
      const isTaskActive = () => page.evaluate(sel => [...document.querySelectorAll(sel)].some(b =>
        /^(任务|Task)$/i.test((b.innerText || '').trim()) && b.getAttribute('aria-pressed') === 'true'), selector);
      const waitClickable = () => page.waitForFunction(sel => {
        const button = [...document.querySelectorAll(sel)].find(b => /^(任务|Task)$/i.test((b.innerText || '').trim()));
        if (!button || !button.offsetWidth || button.disabled ||
            button.getAttribute('aria-disabled') === 'true') return false;
        const rect = button.getBoundingClientRect ? button.getBoundingClientRect() : null;
        if (rect && (rect.width <= 1 || rect.height <= 1)) return false;
        const style = typeof getComputedStyle === 'function' ? getComputedStyle(button) : null;
        return !style || (style.display !== 'none' && style.visibility !== 'hidden' &&
          style.opacity !== '0' && style.pointerEvents !== 'none');
      }, selector, {timeout: 30000});
      stage = 'task_mode_missing';
      await waitClickable();
      const name = await page.evaluate(sel => {
        const button = [...document.querySelectorAll(sel)].find(b => /^(任务|Task)$/i.test((b.innerText || '').trim()));
        return button ? (button.innerText || '').trim() : null;
      }, selector);
      if (!name) return {error: stage};
      stage = 'task_mode_click_failed';
      const locator = `loc=role:button[name=${JSON.stringify(name)}]`;
      let activated = false;
      for (let attempt = 0; attempt < 2 && !activated; attempt++) {
        if (await isTaskActive()) { activated = true; break; }
        await waitClickable();
        try {
          await page.click(locator, {label:'切换 Gemini 任务模式'});
        } catch (err) {
          if (attempt === 1) throw err;
          continue;
        }
        try {
          await page.waitForFunction(sel => [...document.querySelectorAll(sel)].some(b =>
            /^(任务|Task)$/i.test((b.innerText || '').trim()) && b.getAttribute('aria-pressed') === 'true'),
            selector, {timeout: 15000});
          activated = true;
        } catch (err) {
          // Only retry while the switch is still inactive; never resend.
          if (await isTaskActive()) { activated = true; break; }
          if (attempt === 1) throw err;
        }
      }
      if (!activated) return {error: stage};
    }
    stage = 'editor_unavailable';
    const ready = await state();
    if (ready.url !== expected || !ready.input_empty || ready.generating) return {error:'composer_changed'};
    await page.focus(editor);
    stage = 'app_mention_not_found';
    await page.keyboard.type('@' + connector);
    const option = `loc=role:menuitem[name=${JSON.stringify(connector)}]`;
    await page.waitForSelector(option, {state: 'visible', timeout: 8000});
    await page.click(option, {label:'选择项目 MCP 连接器'});
    stage = 'prompt_not_inserted';
    await page.keyboard.insertText(' ' + prompt);
    const draft = await state();
    const block = await blocked(draft);
    if (block) return {error: block};
    if (!draft.input_text.includes(taskId)) return {error: stage};
    // 富文本提及可能省略 @，并插入不换行空格或零宽字符。
    const normalize = text => text.replace(/[\u200b\ufeff]/g, '').replace(/\s+/g, ' ').trim();
    const content = normalize(draft.input_text).replace(/^@\s*/, '');
    if (draft.url !== expected || draft.generating || draft.input_text.length >= 2000 ||
        content !== normalize(`${connector} ${prompt}`)) return {error: 'composer_changed'};
    stage = 'send_unconfirmed';
    await page.click('button[aria-label="发送"],button[aria-label="Send"],button[data-test-id="send-button"],button.send-button', {label:'发送 Gemini 委派任务'});
    if (action === 'submit') return identity;
    return await confirm();
  } catch (err) {
    return {error: stage, code: err.code || err.name};
  } finally {
    if (handBack) await space.handOff();
  }
}
