'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../files/www/luci-static/resources/view/campus-portal-v3.js'), 'utf8');
const calls = [], buttons = {}, inputs = {}, messages = [];
let st = { running: true, state: 'online' }, refresh, status, admin = true;
function E(tag, attrs = {}, children = []) {
	const el = { ...attrs, children, appendChild(child) { this.children.push(child); }, checkValidity: () => true };
	if (tag === 'button') buttons[children[0]] = el;
	if (attrs.id) inputs[attrs.id] = el;
	if (attrs.role === 'status') status = el;
	return el;
}
const rpc = { declare: ({ object, method, params }) => async (...values) => {
	assert.equal(object, 'campus.portal');
	const args = Object.fromEntries((params || []).map((key, i) => [key, values[i]]));
	calls.push({ method, args });
	if (method === 'settings') return { username: 'test', has_password: true, interval: 90, days: '06', start: '', end: '' };
	if (method === 'status') return st;
	return { queued: true };
} };
const view = new Function('view', 'rpc', 'ui', 'poll', 'E', 'L', 'window', source)(
	{ extend: v => v }, rpc, { addNotification: (_, node, level) => messages.push(level) },
	{ add: fn => refresh = fn }, E, { hasViewPermission: () => admin }, { confirm: () => true });

(async () => {
	view.render(await view.load());
	assert.equal(status.textContent, '校园网已认证');
	assert.equal(inputs['cp-password'].value, undefined);
	assert.equal(inputs['cp-night'].checked, true);
	assert.equal(inputs['cp-resume'].value, '06:30');
	inputs['cp-holidays'].value = '2027-03-08\n2027-07-01~2027-08-31';
	inputs['cp-name'].value = 'new';
	await buttons['保存并登录'].click();
	assert.equal(messages.at(-1), 'warning');
	assert(!calls.some(c => c.method === 'save'));
	inputs['cp-password'].value = 'fake account';
	const submitted = buttons['保存并登录'].click();
	assert(buttons['下线'].disabled);
	await submitted;
	const args = calls.find(c => c.method === 'save').args;
	assert.equal(args.username, 'new');
	assert.equal(args.password, 'fake account');
	assert.equal(args.days, '60');
	assert.equal(args.login, true);
	assert.equal(args.night_pause, true);
	assert.equal(args.resume_time, '06:30');
	assert.equal(args.extra_holidays, inputs['cp-holidays'].value);
	assert.equal(inputs['cp-password'].value, '');
	await buttons['仅检测'].click();
	await buttons['下线'].click();
	assert.deepEqual(calls.filter(c => c.method === 'action').map(c => c.args), [{ action: 'check' }, { action: 'logout' }]);
	st = { running: true, state: 'offline', held: true };
	await refresh();
	assert.match(status.textContent, /暂停自动重试/);
	st = { running: true, state: 'night_pause', resume: '06:30' };
	await refresh();
	assert.match(status.textContent, /06:30/);
	assert.equal(!!buttons['仅检测'].disabled, false);
	st = { running: true, state: 'not_desktop' };
	await refresh();
	assert.match(status.textContent, /电脑版登录页.*未提交密码/);
	st = { running: true, state: 'checking' };
	await refresh();
	assert(buttons['保存设置'].disabled);
	admin = false;
	calls.length = 0;
	view.render(await view.load());
	assert.deepEqual(calls.map(c => c.method), ['status']);
	console.log('Campus portal LuCI checks passed');
})().catch(err => { console.error(err); process.exitCode = 1; });
