// Also evaluated as a standalone function by CDP. Never return page content.
async function connectorStep({action, name, digest, url, reuseMenu = false}) {
  const trusted = () => {
    if (window !== window.top || location.protocol !== 'https:' || location.origin !== 'https://gemini.google.com') return false;
    const u = new URL(location.href);
    return !u.username && !u.password;
  };
  const norm = s => (s || '').normalize('NFKC').replace(/[\u200b-\u200d\ufeff]/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
  const text = el => norm(el.innerText || el.getAttribute('aria-label'));
  const visible = el => {
    if (el.closest('[hidden],[inert],[aria-hidden="true"]')) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 1 || rect.height <= 1) return false;
    for (let p = el; p; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') return false;
    }
    return true;
  };
  const all = (root, selector) => [...root.querySelectorAll(selector)].filter(visible);
  const enabled = e => !e.disabled && !e.readOnly && e.getAttribute('aria-disabled') !== 'true';
  const controls = 'button,[role="button"],a,[role="menuitem"],[role="option"]';
  const options = '[role="menuitem"],[role="option"],mat-option,.mention-item';
  const manage = /^(查看所有关联应用|查看所有应用|管理关联应用|管理应用|关联应用|view all (connected )?(apps|extensions)|manage (connected )?(apps|extensions)|connected apps)$/;
  const isManageEntry = e => {
    if (manage.test(text(e))) return true;
    // Gemini's Chinese @ menu includes a second line in the button text.
    // Require the matching accessible label too, not just a title prefix.
    const parts = lines(e).map(norm);
    return e.getAttribute('role') === 'menuitem' && parts.length === 2 &&
      parts[0] === '查看所有关联应用' && parts[1] === norm('通过常用的应用，获享更智能的帮助') &&
      norm(e.getAttribute('aria-label')) === parts.join(', ');
  };
  const create = /^(创建|添加|新建)(自定义|自定义 mcp |mcp )应用$|^(create|add|new) (a )?custom (mcp )?app$/;
  const settingsPage = () => /^\/(u\/\d+\/)?customize\/connectors\/?$/.test(location.pathname);
  const isCreateEntry = e => create.test(text(e)) || (settingsPage() && text(e) === '自定义' &&
    norm(e.getAttribute('aria-label')) === '创建自定义应用');
  const risk = /captcha|unusual traffic|verify (that )?you are human|sign in to continue|oauth|authorize|authorization required|i agree|terms of service|security (check|warning)|privacy (notice|warning)|at your own risk|understand the risk|trust this|allow access|人机验证|验证码|身份验证|登录以继续|授权|同意|风险|安全警告|隐私提示|隐私声明|信任此|允许访问/i;
  const consent = /^(sign in|log in|allow( once)?|always allow|accept|agree|confirm|continue anyway|登录|登入|允许|始终允许|接受|确认|仍要继续)$/;
  const dialogs = () => all(document, '[role="dialog"],[role="alertdialog"],dialog[open],[aria-modal="true"]');
  const blocked = () => risk.test(document.body.innerText) || all(document, controls).some(b => {
    const aria = norm(b.getAttribute('aria-label'));
    return consent.test(text(b)) || consent.test(aria) || risk.test(aria);
  }) ||
    all(document, 'iframe[src*="captcha"],iframe[src*="challenge"],remy-confirmation-card-v2,[role="alertdialog"]').length;
  const wanted = norm(name);
  const lines = el => (el.innerText || '').split(/\n/).map(s => s.trim()).filter(Boolean);
  const named = el => lines(el).some(s => norm(s) === wanted) || norm(el.getAttribute('aria-label')) === wanted;
  const label = e => norm(e.getAttribute('aria-label') || e.placeholder || e.labels?.[0]?.innerText || e.name || e.id);
  const endpoint = e => /^(?:(?:mcp|remote) )?(?:server )?(?:url|endpoint|address)|^(?:mcp\s*)?(?:服务器)?(?:网址|地址|链接)/.test(label(e));
  const title = e => /^(?:(?:app|server|connector|display) )?(?:name|title)|^(?:应用|服务器|连接器|显示)?名称/.test(label(e));
  const rows = () => {
    const items = all(document, 'li,[role="listitem"],[role="row"],mat-list-item,mat-card,[data-app-name],.app-card,.app-item,customize-card');
    return items.filter(e => named(e) && !items.some(child => child !== e && e.contains(child) && named(child)));
  };
  async function verify(container) {
    const values = new Set(lines(container).filter(s => /^https:\/\//.test(s)));
    for (const e of all(container, 'input,textarea').filter(endpoint)) values.add(e.value);
    if (values.size !== 1) return 'binding_unconfirmed';
    const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode([...values][0]));
    const actual = Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, '0')).join('');
    return trusted() && actual === digest ? 'matched' : 'binding_unconfirmed';
  }
  async function detailPanel() {
    if (!settingsPage()) return null;
    const panels = all(document, '[role="region"]').filter(e => all(e, '.connector-url-text').length);
    if (!panels.length) return null;
    if (panels.length !== 1) return 'binding_unconfirmed';
    const panel = panels[0], headings = all(panel, 'h1'), urls = all(panel, '.connector-url-text');
    if (headings.length !== 1 || norm(headings[0].innerText) !== wanted || urls.length !== 1 ||
        !lines(panel).includes(urls[0].innerText.trim())) return 'binding_unconfirmed';
    return verify(panel);
  }
  const deadline = Date.now() + 8000;
  let filled = false;
  let inventory = null;
  do {
    if (!trusted()) return 'wrong_origin';
    if (!document.body || document.readyState === 'loading') continue;
    if (blocked()) return 'needs_human';
    const modals = dialogs();
    if (modals.length > 1) return 'needs_human';
    const dialog = modals[0];
    if (action === 'start') {
      if (reuseMenu && settingsPage() && !location.search && !location.hash && !dialog &&
          (all(document, controls).filter(isCreateEntry).length === 1 || await detailPanel() === 'matched') &&
          !all(document, 'input,textarea,[contenteditable="true"]').some(e => e.value || e.innerText)) {
        const links = all(document, 'a[href="/app"]').filter(e =>
          /^(发起新对话|new chat)$/.test(norm(e.getAttribute('aria-label'))) &&
          !e.getAttribute('target') && !e.hasAttribute?.('download'));
        if (links.length === 1) {
          links[0].click();
          return 'returning_home';
        }
        return 'settings_open';
      }
      if (dialog || !/^\/(u\/\d+\/)?app\/?$/.test(location.pathname)) return 'needs_human';
      const editors = all(document, 'div.ql-editor[contenteditable="true"],rich-textarea [contenteditable="true"],div[role="textbox"][contenteditable="true"]');
      if (editors.length !== 1) continue;
      // A previous, pre-submit attempt may have left its own @ menu open.
      // Reuse it without altering the editor or typing a second character.
      if (reuseMenu && document.activeElement === editors[0] && /^@\n?$/.test(editors[0].innerText)) {
        const entries = all(document, controls).filter(isManageEntry);
        if (entries.length === 1 && enabled(entries[0])) return 'menu_open';
        if (!entries.length && all(document, '[role="menu"] [role="menuitem"]').length) return 'menu_open';
      }
      if (norm(editors[0].innerText)) return 'input_not_empty';
      editors[0].focus();
      return document.activeElement === editors[0] ? 'focused' : 'settings_unavailable';
    }
    if (action === 'menu') {
      if (dialog) return 'needs_human';
      const entries = all(document, controls).filter(isManageEntry);
      const mentions = all(document, options).filter(e => text(e) === wanted || norm(e.getAttribute('aria-label')) === wanted);
      if (mentions.length > 1) return 'duplicate_name';
      if (entries.length !== 1 || !enabled(entries[0])) continue;
      entries[0].click();
      return mentions.length ? 'listed' : 'missing';
    }
    if (action === 'details') {
      if (!dialog) {
        const result = await detailPanel();
        if (result) return result;
        continue;
      }
      if (!named(dialog) && !all(dialog, 'input,textarea').some(e => title(e) && norm(e.value) === wanted))
        return 'binding_unconfirmed';
      return verify(dialog);
    }
    if (action === 'inspect' || action === 'open') {
      if (dialog && !/connected apps|关联应用|管理应用/.test(text(dialog))) return 'needs_human';
      if (all(document, '[aria-busy="true"],[role="progressbar"],mat-spinner').length) continue;
      const matches = rows();
      if (matches.length > 1) return 'duplicate_name';
      if (matches.length) {
        if (action === 'open') return 'binding_unconfirmed';
        const row = matches[0];
        if (lines(row).some(s => /^https:\/\//.test(s)) || all(row, 'input,textarea').some(endpoint)) return verify(row);
        const details = all(row, 'button,[role="button"]').filter(b => /^(details|view details|app details|edit|edit app|详情|查看详情|应用详情|编辑|编辑应用)$/.test(text(b)));
        if (settingsPage() && row.tagName === 'CUSTOMIZE-CARD' && !details.length) {
          details.push(...all(row, 'button.card-primary-action').filter(b =>
            norm(b.getAttribute('aria-label')) === wanted && !b.getAttribute('aria-pressed') &&
            !b.getAttribute('aria-checked') && !b.getAttribute('role')));
        }
        if (details.length !== 1 || !enabled(details[0])) return 'binding_unconfirmed';
        details[0].click();
        return 'details';
      }
      // An unrecognized card layout must not turn an existing app into a create.
      if (named(dialog || document.body)) return 'binding_unconfirmed';
      const buttons = all(dialog || document, controls).filter(isCreateEntry);
      if (buttons.length !== 1 || !enabled(buttons[0])) continue;
      if (action === 'inspect') {
        // Gemini renders the create button before its asynchronous card list.
        // A positive match above is immediate. Require a stable inventory for
        // absence, then recheck it in the separate 'open' step.
        if (settingsPage() && !dialog) {
          const count = all(document, 'customize-card').length;
          if (inventory?.count !== count) inventory = {count, since: Date.now()};
          if (Date.now() - inventory.since < 1200) continue;
        }
        return 'absent';
      }
      buttons[0].click();
      return 'opened';
    }
    if (action === 'after') {
      if (!dialog && rows().length === 1) return 'created';
      continue;
    }
    if (!dialog) continue;
    const heading = all(dialog, 'h1,h2,h3,[role="heading"],mat-dialog-title').map(text);
    if (![...heading, norm(dialog.getAttribute('aria-label')), norm(lines(dialog)[0])].some(s => create.test(s)))
      return 'needs_human';
    if (/risk|warn|privacy|trust|permission|allow|consent|terms|accept|安全|隐私|信任|许可|允许|条款|确认/.test(text(dialog)) ||
        all(dialog, 'input[type="checkbox"],[role="checkbox"],select,[role="combobox"]').length) return 'needs_human';
    const fields = all(dialog, 'input,textarea');
    const urls = fields.filter(endpoint), names = fields.filter(title);
    if (urls.length !== 1 || names.length > 1 || fields.length !== 1 + names.length ||
        fields.some(e => !enabled(e) || !['text','url','textarea'].includes(e.type))) return 'form_changed';
    const target = urls[0], app = names[0];
    const buttons = all(dialog, 'button,[role="button"]').filter(e => app ?
      /^(create|add|创建|添加)$/.test(text(e)) || create.test(text(e)) : /^(next|下一步)$/.test(text(e)));
    if (buttons.length !== 1) return 'needs_human';
    if (!filled) {
      if (target.value || app?.value) return 'form_changed';
      if (action === 'form') return 'ready';
      if (action !== 'submit' || !url) return 'form_changed';
      const set = (e, value) => {
        const proto = e.tagName === 'INPUT' ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
        Object.getOwnPropertyDescriptor(proto, 'value').set.call(e, value);
        e.dispatchEvent(new Event('input', {bubbles:true}));
        e.dispatchEvent(new Event('change', {bubbles:true}));
      };
      if (app) set(app, name);
      if (!trusted() || blocked() || !visible(target) || !dialog.contains(target)) return 'form_changed';
      set(target, url);
      filled = {dialog, target, app, button:buttons[0]};
      continue;
    }
    if (dialog !== filled.dialog || target !== filled.target || app !== filled.app || buttons[0] !== filled.button ||
        target.value !== url || (app && app.value !== name)) return 'form_changed';
    if (!enabled(buttons[0])) continue;
    buttons[0].click();
    return 'submitted';
  } while (Date.now() < deadline && await new Promise(resolve => setTimeout(() => resolve(true), 150)));
  return action === 'after' ? 'submission_uncertain' : 'settings_unavailable';
}

async function runConnector({spaceName, resume, params, secretPath, project, origin, typedMention = false}) {
  try {
    const entry = (await listTaskSpaces()).find(s => s.name === spaceName);
    if (entry && entry.ownership !== 'agent') return 'ego_user_control';
    if (resume && !entry) return 'ego_unavailable';
    const space = await taskSpace(entry ? entry.id : spaceName);
    const pages = await space.pages();
    const page = pages[0];
    if (pages.length !== 1 || page.label !== 'p1' || page.openedBy !== 'agent' || (await space.tabs()).length !== 1)
      return 'ego_user_control';
    const trusted = async () => {
      const u = new URL(await page.url());
      return u.protocol === 'https:' && u.origin === 'https://gemini.google.com' && !u.username && !u.password;
    };
    // The editor can be usable while other resources still delay 'load'.
    // Leave room for the 8 s DOM check inside the 45 s transport timeout.
    const openHome = () => page.goto('https://gemini.google.com/app',
      {waitUntil: 'domcontentloaded', timeout: 34000});
    if (params.action === 'start' && (!entry || await page.url() === 'about:blank')) {
      await openHome();
    }
    if (!await trusted()) {
      await space.handOff();
      return 'wrong_origin';
    }
    if (params.action === 'finish') {
      await space.finish({keep: []});
      return 'finished';
    }
    if (params.action === 'submit') {
      const {readFile} = await import('node:fs/promises');
      const {createHash} = await import('node:crypto');
      const data = JSON.parse(await readFile(secretPath, 'utf8'));
      const token = data.projects?.[project]?.token ?? (data.project === project ? data.token : null);
      const url = `${origin}/mcp/${token}`;
      if (!token || createHash('sha256').update(url).digest('hex') !== params.digest) return 'binding_changed';
      params.url = url;
    }
    const mentionEditor = '.ql-editor[contenteditable=true]';
    const mentionTtl = 600000;
    const typedFlag = typedMention === true || params.typedMention === true;
    const mentionMarker = async () => {
      try {
        return await page.evaluate(args => {
          const editors = [...document.querySelectorAll(args.selector)];
          if (editors.length !== 1) return null;
          const editor = editors[0];
          const items = [...document.querySelectorAll('[role=menu] [role=menuitem]')].filter(x => x.offsetWidth);
          const dialog = !!document.querySelector('[role=dialog],dialog[open]');
          const raw = (editor.innerText || '').trim();
          const focused = document.activeElement === editor;
          // The window property survives editor re-renders and separate
          // ego-browser contexts; only the URL string proves same page.
          let owned = false;
          try {
            const m = window.__geminiConnectTypedMention;
            const samePage = m && (typeof m.href === 'string'
              ? m.href === location.href
              : (m.pathname === undefined || m.pathname === location.pathname));
            if (m && m.selector === args.selector && samePage &&
                typeof m.token === 'string' && typeof m.at === 'number') {
              const now = Date.now();
              owned = now - m.at >= 0 && now - m.at <= args.ttl;
            }
          } catch {}
          const matches = items.filter(x => ((x.ariaLabel || x.innerText || '').trim()) === args.name).length;
          return {editor: true, raw, focused, menu: items.length, matches, dialog, owned};
        }, {selector: mentionEditor, ttl: mentionTtl, name: params.name});
      } catch {
        return null;
      }
    };
    const markTypedMention = async () => {
      const token = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
      const at = Date.now();
      try {
        await page.evaluate(args => {
          try {
            window.__geminiConnectTypedMention = {
              selector: args.selector, token: args.token, at: args.at,
              href: location.href,
            };
            return true;
          } catch {
            return false;
          }
        }, {selector: mentionEditor, token, at});
      } catch {}
    };
    const clearTypedMention = async () => {
      try {
        await page.evaluate(() => {
          try { delete window.__geminiConnectTypedMention; } catch {}
          try { window.__geminiConnectTypedMention = undefined; } catch {}
          return true;
        });
      } catch {}
    };
    const reuseMenu = params.action === 'start' && !!entry;
    let result = await page.evaluate(connectorStep, {...params, reuseMenu});
    if (reuseMenu && (result === 'settings_open' || result === 'returning_home')) {
      if (result === 'settings_open') await openHome();
      else await page.waitForFunction(() => /^\/(u\/\d+\/)?app\/?$/.test(location.pathname),
        undefined, {timeout: 25000});
      if (!await trusted()) {
        await space.handOff();
        return 'wrong_origin';
      }
      result = await page.evaluate(connectorStep, params);
    }
    // Some versions of Gemini omit the manage link from a populated @ menu.
    // Only clean a single @ that this setup run can prove it typed itself and
    // that is still focused; preserve every other or ambiguous draft.
    if (params.action === 'menu' && result === 'settings_unavailable' && await trusted()) {
      const proof = await mentionMarker();
      if (proof?.editor && !proof.dialog) {
        const listed = proof.matches > 1 ? null : proof.matches ? 'listed' : 'missing';
        const owned = proof.raw === '@' && proof.focused && proof.menu > 0 && (typedFlag || proof.owned);
        if (listed && owned) {
          const prefix = new URL(await page.url()).pathname.match(/^\/(u\/\d+\/)?app\/?$/);
          if (!prefix) return 'settings_unavailable';
          await page.keyboard.press('Escape');
          await page.focus(mentionEditor);
          let safe = false;
          try {
            safe = await page.evaluate(args => {
              const editors = [...document.querySelectorAll(args.selector)];
              if (editors.length !== 1) return false;
              const editor = editors[0];
              if (document.activeElement !== editor || (editor.innerText || '').trim() !== '@') return false;
              if (args.typed) return true;
              try {
                const m = window.__geminiConnectTypedMention;
                const samePage = m && (typeof m.href === 'string'
                  ? m.href === location.href
                  : (m.pathname === undefined || m.pathname === location.pathname));
                if (!m || m.selector !== args.selector || !samePage ||
                    typeof m.token !== 'string' || typeof m.at !== 'number') return false;
                const now = Date.now();
                return now - m.at >= 0 && now - m.at <= args.ttl;
              } catch {
                return false;
              }
            }, {selector: mentionEditor, ttl: mentionTtl, typed: typedFlag});
          } catch {
            safe = false;
          }
          if (!safe) return 'input_not_empty';
          await page.keyboard.press('End');
          await page.keyboard.press('Backspace');
          await page.waitForFunction(sel => document.querySelector(sel)?.innerText.trim() === '',
            mentionEditor, {timeout: 3000});
          await clearTypedMention();
          await page.goto('https://gemini.google.com/' + (prefix[1] || '') + 'customize/connectors',
            {waitUntil:'domcontentloaded', timeout:24000});
          if (!await trusted()) return 'wrong_origin';
          await page.waitForSelector('customize-card', {timeout:10000});
          return listed;
        }
        if (proof.raw) return 'input_not_empty';
      }
    }
    if (result === 'menu_open') return 'focused';
    if (result === 'focused') {
      await page.keyboard.type('@');
      await markTypedMention();
    }
    if (params.action === 'menu' && (result === 'listed' || result === 'missing')) {
      await clearTypedMention();
      // The menu click may start a delayed in-page transition. Don't spend
      // the inspection budget waiting on the previous page.
      await page.waitForFunction(() => !/^\/(u\/\d+\/)?app\/?$/.test(location.pathname) ||
        !!document.querySelector('[role="dialog"],[role="alertdialog"],dialog[open],[aria-modal="true"]'),
        undefined, {timeout: 30000});
    }
    if (['needs_human','wrong_origin','form_changed','submission_uncertain','binding_unconfirmed','duplicate_name'].includes(result))
      await space.handOff();
    return result;
  } catch {
    return ['submit','after'].includes(params.action) ? 'submission_uncertain' : 'ego_unavailable';
  }
}
