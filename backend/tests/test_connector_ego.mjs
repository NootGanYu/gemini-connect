// Execute the shipped page code against local fixtures, without a browser.
import {readFileSync} from 'node:fs';
import {createHash, webcrypto} from 'node:crypto';
import assert from 'node:assert/strict';
import vm from 'node:vm';

const script = readFileSync(new URL('../gemini_connect/connector_ego.js', import.meta.url), 'utf8');
class Element {
  constructor(tag, text = '', children = []) {
    this.tag = tag;
    this.innerText = text;
    this.children = children;
    this.clicks = 0;
  }
  getAttribute(key) {
    if (key === 'role' && this.tag === '[role="menuitem"]') return 'menuitem';
    return key === 'aria-label' ? this.label : null;
  }
  getBoundingClientRect() { return {width: this.hidden ? 0 : 100, height: 22}; }
  closest() { return null; }
  contains(child) { return this.children.includes(child); }
  querySelectorAll(selectors) { return this.children.filter(c => selectors.split(',').includes(c.tag)); }
  click() { this.clicks++; }
  dispatchEvent() {}
}
class Field extends Element {
  constructor(label) {
    super('input'); this.type = 'text'; this.label = label; this.tagName = 'INPUT'; this.value = '';
  }
  get value() { return this.current; }
  set value(v) { this.current = v; }
}
const home = 'https://gemini.google.com/app';
const document = new Element('body');
document.body = document;
const context = vm.createContext({document, location: new URL(home), HTMLInputElement: Field,
  getComputedStyle: () => ({}), setTimeout, crypto: webcrypto, URL, TextEncoder, Event,
  window: {}, listTaskSpaces: async () => [{name:'demo', id:2, ownership:'user'}]});
context.window.top = context.window;
vm.runInContext(script, context);
const name = 'My App';
const url = 'https://example.test/mcp/' + 'dummy'.repeat(8);
const digest = createHash('sha256').update(url).digest('hex');
const step = action => context.connectorStep({action, name, url, digest});
const button = label => new Element('button', label);
const menu = label => new Element('[role="menuitem"]', label);
const nameField = new Field('应用名称');
const endpoint = new Field('MCP Server URL');
const submit = button('创建');
const dialog = new Element('[role="dialog"]', '创建自定义应用', [nameField, endpoint, submit]);
const outside = button('创建');
document.children = [dialog, outside];
for (const bad of ['https://gemini.google.com:9443/', 'https://gemini.google.com.evil.test/',
  'https://user@gemini.google.com/', 'http://gemini.google.com/', 'https://accounts.google.com/']) {
  context.location = new URL(bad);
  assert.equal(await step('submit'), 'wrong_origin');
}
context.location = new URL(home);
for (const blocker of ['我已了解风险', '隐私提示', 'OAuth', '验证码', 'Verify you are human']) {
  document.innerText = blocker;
  assert.equal(await step('submit'), 'needs_human');
}
document.innerText = '';
document.children.push(new Element('[role="dialog"]'));
assert.equal(await step('submit'), 'needs_human');
document.children.pop();
assert.equal(endpoint.value, '');
assert.equal(submit.clicks, 0);
assert.equal(await step('form'), 'ready');
assert.equal(await step('submit'), 'submitted');
assert.equal(endpoint.value, url);
assert.equal(nameField.value, name);
assert.equal(submit.clicks, 1);
assert.equal(outside.clicks, 0);
assert.equal(await step('submit'), 'form_changed');
for (const entry of ['查看所有关联应用', 'Manage connected apps']) {
  const manage = menu(entry);
  document.children = [menu(name), menu(name), manage];
  assert.equal(await step('menu'), 'duplicate_name');
  assert.equal(manage.clicks, 0);
  document.children[0].hidden = true;
  assert.equal(await step('menu'), 'listed');
  assert.equal(manage.clicks, 1);
}
const liveTitle = '查看所有关联应用';
const liveHelp = '通过常用的应用，获享更智能的帮助';
const liveEntry = menu(`${liveTitle}\n${liveHelp}`);
liveEntry.label = `${liveTitle}, ${liveHelp}`;
const differentLabel = menu(liveEntry.innerText);
differentLabel.label = '其他菜单项';
const differentHelp = menu(`${liveTitle}\n其他选项`);
differentHelp.label = `${liveTitle}, 其他选项`;
const wrongRole = button(liveEntry.innerText);
wrongRole.label = liveEntry.label;
document.children = [differentLabel, differentHelp, wrongRole, liveEntry];
assert.equal(await step('menu'), 'missing');
assert.deepEqual(document.children.map(e => e.clicks), [0, 0, 0, 1]);
const row = new Element('li', `${name}\n${url}`);
document.children = [row, button('Create custom app')];
assert.equal(await step('inspect'), 'matched');
row.innerText += 'x';
assert.equal(await step('inspect'), 'binding_unconfirmed');
row.innerText = name;
assert.equal(await step('inspect'), 'binding_unconfirmed');
document.children.push(new Element('li', name));
assert.equal(await step('inspect'), 'duplicate_name');
assert.equal(await context.runConnector({spaceName:'demo',resume:true,params:{action:'start'}}), 'ego_user_control');
const editor = new Element('div.ql-editor[contenteditable="true"]', '@\n');
document.children = [editor, liveEntry];
document.activeElement = editor;
assert.equal(await step('start'), 'input_not_empty');
let typed = 0;
const page = {label:'p1', openedBy:'agent', url:async () => home,
  evaluate:(fn, params) => fn(params), keyboard:{type:async () => { typed++; }}};
context.listTaskSpaces = async () => [{name:'demo', id:2, ownership:'agent'}];
context.taskSpace = async () => ({pages:async () => [page], tabs:async () => [page]});
const reopen = () => context.runConnector({spaceName:'demo', resume:false, params:{action:'start'}});
assert.equal(await reopen(), 'focused');
document.children.push(menu(liveTitle));
assert.equal(await reopen(), 'input_not_empty');
document.children.pop();
editor.innerText = '@draft';
assert.equal(await reopen(), 'input_not_empty');
editor.innerText = '@';
document.activeElement = null;
assert.equal(await reopen(), 'input_not_empty');
assert.equal(typed, 0);

// The live Gemini settings page uses a shortened visible label and a full
// accessible name. Only the dedicated settings route can be reopened.
const settings = new URL('/customize/connectors', home);
context.location = settings;
const createButton = button('自定义');
createButton.label = '创建自定义应用';
const decoy = button('移除');
decoy.label = createButton.label;
document.children = [createButton, decoy];
assert.equal(await step('inspect'), 'absent');
assert.equal(await step('open'), 'opened');
assert.deepEqual([createButton.clicks, decoy.clicks], [1, 0]);
const returnToMenu = () => context.connectorStep({action:'start', name, digest, reuseMenu:true});
assert.equal(await returnToMenu(), 'settings_open');
const navigations = [];
page.goto = async (url, options) => {
  navigations.push(options);
  if (options?.waitUntil !== 'domcontentloaded' || options.timeout < 31000) throw Error('navigation timed out');
  context.location = new URL(url);
};
page.url = async () => context.location.href;
page.evaluate = (fn, params) => context.location === settings ? fn(params) : 'focused';
assert.equal(await reopen(), 'focused');
assert.equal(typed, 1);
assert.equal(navigations.length, 1);
assert.ok(navigations[0].timeout + 8000 < 45000);
context.location = settings;
const homeLink = new Element('a[href="/app"]', '发起新对话');
homeLink.label = '发起新对话';
document.children.push(homeLink);
assert.equal(await returnToMenu(), 'returning_home');
assert.equal(homeLink.clicks, 1);
homeLink.label = '其他操作';
assert.equal(await returnToMenu(), 'settings_open');
assert.equal(homeLink.clicks, 1);
document.children.pop();
const search = new Field('搜索');
search.value = 'unfinished search';
document.children.push(search);
assert.equal(await returnToMenu(), 'needs_human');
document.children.pop();
document.children.push(dialog);
assert.equal(await returnToMenu(), 'needs_human');
document.children.pop();
const primary = new Element('button.card-primary-action');
primary.label = name;
const card = new Element('customize-card', name, [primary]);
card.tagName = 'CUSTOMIZE-CARD';
document.children = [createButton, card];
assert.equal(await step('open'), 'binding_unconfirmed');
assert.equal(await step('inspect'), 'details');
assert.equal(primary.clicks, 1);
primary.label = 'Another app';
assert.equal(await step('inspect'), 'binding_unconfirmed');
assert.equal(primary.clicks, 1);
assert.equal(createButton.clicks, 1);

const heading = new Element('h1', name);
const endpointText = new Element('.connector-url-text', url);
const region = new Element('[role="region"]', `${name}\n${url}`, [heading, endpointText]);
homeLink.label = '发起新对话';
document.children = [region, homeLink];
assert.equal(await step('details'), 'matched');
assert.equal(await returnToMenu(), 'returning_home');
heading.innerText = 'Wrong app';
assert.equal(await step('details'), 'binding_unconfirmed');
assert.equal(await returnToMenu(), 'needs_human');
heading.innerText = name;
region.innerText += 'x';
assert.equal(await step('details'), 'binding_unconfirmed');
assert.equal(await returnToMenu(), 'needs_human');
assert.equal(homeLink.clicks, 2);
// The "custom" button can render before the connected app cards.
primary.label = name;
document.children = [createButton];
setTimeout(() => document.children.push(card), 40);
assert.equal(await step('inspect'), 'details');
assert.equal(createButton.clicks, 1);
