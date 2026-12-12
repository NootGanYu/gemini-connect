// 由 ego-browser nodejs 从标准输入执行。参数仅含触发指令，不含任务正文或租约。
async function run(input) {
  const { session, action, connector, prompt, taskId, mode, probe } = input;
  let stage = 'ego_space_unavailable';
  let space;
  try {
    if (session) {
      const entry = (await listTaskSpaces()).find(s => s.id === session.spaceId);
      if (!entry || entry.name !== session.name || entry.ownership !== 'agent') return {error: 'ego_space_unavailable'};
      space = await taskSpace(entry.id);
    } else {
      space = await taskSpace(`Gemini ${taskId}`);
    }
    const pages = await space.pages();
    const page = pages.find(p => p.label === (session?.label ?? 'p1'));
    if (!page || page.openedBy !== 'agent') return {error: 'ego_page_unavailable'};
    if (session && await page.url() !== session.chatUrl) return {error: 'chat_mismatch'};
    if (!session) {
      stage = 'gemini_navigation_failed';
      await page.goto('https://gemini.google.com/app');
    }
    const state = async () => JSON.parse(await page.evaluate(probe));
    async function blocked(s) {
      const reason = s.login_redirect ? 'login' : s.captcha_required ? 'captcha' :
        s.approval_card ? 'approval' : s.rate_limited ? 'rate_limited' : null;
      if (reason && reason !== 'rate_limited') await space.handOff();
      return reason;
    }
    if (action === 'probe') return {error: await blocked(await state())};

    stage = 'gemini_not_ready';
    const check = await blocked(await state());
    if (check) return {error: check};
    const editor = 'div.ql-editor[contenteditable="true"], rich-textarea [contenteditable="true"], div[role="textbox"][contenteditable="true"]';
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
    if (action === 'finish') {
      if (pages.length !== 1 || (await space.tabs()).length !== 1) return {error: 'unexpected_tabs'};
      if (await page.url() !== session.chatUrl) return {error: 'chat_mismatch'};
      await space.finish({keep: []});
      return {finished: true};
    }
    // 已进入任务对话时，Gemini 不再显示首页的模式切换按钮。
    if (!session && mode === 'task' && !initial.task_active) {
      stage = 'task_mode_unavailable';
      const selector = 'button[aria-pressed], button.gem-segmented-button-action';
      await page.waitForFunction(sel => [...document.querySelectorAll(sel)].some(b => b.offsetWidth && /^(任务|Task)$/i.test(b.innerText.trim())), selector, {timeout: 12000});
      const name = await page.evaluate(sel => [...document.querySelectorAll(sel)].find(b => b.offsetWidth && /^(任务|Task)$/i.test(b.innerText.trim())).innerText.trim(), selector);
      await page.click(`loc=role:button[name="${name}"]`, {label:'切换 Gemini 任务模式'});
      await page.waitForFunction(sel => [...document.querySelectorAll(sel)].some(b => /^(任务|Task)$/i.test(b.innerText.trim()) && b.getAttribute('aria-pressed') === 'true'), selector, {timeout: 8000});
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
    await page.waitForFunction(sel => /\/app\/[\w-]+/.test(location.pathname) && [...document.querySelectorAll(sel)].some(e => e.offsetWidth && !e.innerText.trim()), editor, {timeout: 20000});
    const chatUrl = await page.url();
    if (session && chatUrl !== expected) return {error: 'chat_mismatch'};
    return {spaceId: space.spaceId, name: space.name, label: page.label, chatUrl};
  } catch (err) {
    return {error: stage, code: err.code || err.name};
  }
}
