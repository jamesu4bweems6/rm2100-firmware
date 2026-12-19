'use strict';
'require view';
'require rpc';
'require ui';
'require poll';

var statusRPC = rpc.declare({ object: 'campus.portal', method: 'status' });
var settingsRPC = rpc.declare({ object: 'campus.portal', method: 'settings' });
var actionRPC = rpc.declare({ object: 'campus.portal', method: 'action', params: [ 'action' ] });
var saveRPC = rpc.declare({
	object: 'campus.portal', method: 'save',
	params: [ 'enabled', 'username', 'password', 'interval', 'start', 'end', 'days', 'login',
		'night_pause', 'resume_time', 'extra_holidays' ]
});

var states = {
	disabled: '自动认证已关闭',
	scheduled: '当前不在自动认证时段',
	night_pause: '学校夜间断网时段，已暂停自动认证',
	missing: '请填写学号和密码',
	checking: '正在连接校园网门户…',
	online: '校园网已认证',
	other_account: '当前连接的账号不匹配，未执行登录或下线',
	offline: '校园网未认证',
	maintenance: '校园网暂停服务或当前时段不可用',
	unreachable: '无法连接认证入口，请检查 WAN 连接',
	unexpected: '未识别到学校的登录页，未发送密码',
	page_failed: '无法打开学校的登录页',
	bad_config: '门户参数缺失或会话已变更，未发送密码',
	not_desktop: '学校未返回电脑版登录页，未提交密码',
	interactive: '门户需要额外验证，请在浏览器中登录',
	binding: '请在学校登录页完成设备绑定',
	cooldown: '认证服务器限制重试',
	expired: '等待期已结束，尚未重新确认状态',
	rejected: '学校拒绝了认证，请核对学号、密码和账号状态',
	logout_failed: '学校未确认下线，请重新检测',
	bad_reply: '认证响应无效，请重新检测',
	error: '认证服务遇到错误，请检查配置和网络'
};

function field(title, control, note) {
	return E('div', { 'class': 'cbi-value' }, [
		E('label', { 'class': 'cbi-value-title', 'for': control.id }, [ title ]),
		E('div', { 'class': 'cbi-value-field' }, [
			control, E('div', { 'class': 'cbi-value-description' }, [ note || '' ])
		])
	]);
}

function button(text, style, fn) {
	return E('button', { type: 'button', 'class': 'btn cbi-button ' + style, click: fn }, [ text ]);
}

function describe(st) {
	if (!st.running)
		return '认证服务未运行';
	if (st.pending)
		return '请求已提交，等待处理…';
	var text = states[st.state] || '等待首次检测';
	if (st.code != null)
		text += '（返回码 ' + st.code + '）';
	if (st.state === 'cooldown')
		text += '，请等到 ' + new Date(st.until * 1000).toLocaleString();
	if (st.state === 'night_pause')
		text += '，早上 ' + st.resume + ' 恢复检测';
	if (st.held)
		text += '。已暂停自动重试，保存设置或登录可恢复。';
	return text;
}

return view.extend({
	handleSaveApply: null,
	handleSave: null,
	handleReset: null,

	load: function() {
		return Promise.all([ statusRPC(), L.hasViewPermission() ? settingsRPC() : null ]);
	},

	render: function(data) {
		var cfg = data[1], submitting = false, buttons = [];
		var state = E('strong', { role: 'status', 'aria-live': 'polite' });
		var checked = E('small');
		var root = E('div', {}, [
			E('h2', {}, [ '校园网认证' ]),
			E('div', { 'class': 'cbi-section' }, [
				E('h3', {}, [ state ]), checked,
				E('p', {}, [ '入口 ', E('a', { href: 'http://3.3.3.3/', target: '_blank', rel: 'noreferrer' }, [ 'http://3.3.3.3/' ]),
					' · 仅向 10.1.110.2 提交登录。学校使用明文 HTTP，请仅在可信的校园网内使用。' ])
			])
		]);

		function display(st) {
			state.textContent = describe(st);
			checked.textContent = st.updated ? '状态更新于 ' + new Date(st.updated * 1000).toLocaleString() : '';
			buttons.forEach(function(b) {
				b.disabled = submitting || !st.running || st.pending || st.state === 'checking';
			});
		}

		function refresh() {
			return statusRPC().then(display);
		}

		poll.add(refresh, 3);
		display(data[0]);
		if (!cfg)
			return root;

		var name = E('input', { id: 'cp-name', type: 'text', autocomplete: 'off', maxlength: 128, value: cfg.username });
		var password = E('input', { id: 'cp-password', type: 'password', autocomplete: 'new-password',
			maxlength: 256, placeholder: cfg.has_password ? '已保存，留空不更改' : '输入校园网密码' });
		var enabled = E('input', { id: 'cp-enabled', type: 'checkbox' });
		enabled.checked = cfg.enabled;
		var seconds = E('input', { id: 'cp-seconds', type: 'number', min: 30, max: 3600, value: cfg.interval });
		var start = E('input', { id: 'cp-start', type: 'time', value: cfg.start });
		var end = E('input', { id: 'cp-end', type: 'time', value: cfg.end });
		var night = E('input', { id: 'cp-night', type: 'checkbox' });
		night.checked = cfg.night_pause !== false;
		var resume = E('input', { id: 'cp-resume', type: 'time', value: cfg.resume_time || '06:30' });
		var holidays = E('textarea', { id: 'cp-holidays', rows: 3, maxlength: 2048,
			placeholder: 'YYYY-MM-DD 或 YYYY-MM-DD~YYYY-MM-DD', style: 'width:100%;max-width:34em' });
		holidays.value = (cfg.extra_holidays || '').split(' ').join('\n');
		var days = [], week = E('div', { id: 'cp-week' });
		[ 1, 2, 3, 4, 5, 6, 0 ].forEach(function(i) {
			var opt = E('input', { type: 'checkbox', value: String(i) });
			opt.checked = cfg.days.indexOf(String(i)) >= 0;
			days.push(opt);
			week.appendChild(E('label', { style: 'display:inline-block;margin-right:1em' }, [ opt, ' 周' + '日一二三四五六'[i] ]));
		});

		function notify(text, level) {
			ui.addNotification(null, E('p', {}, [ String(text) ]), level);
		}

		function submit(action) {
			if (submitting)
				return;
			var save = action === 'save' || action === 'login';
			if (save && (enabled.checked || action === 'login') &&
			    (!name.value.trim() || (!password.value && (!cfg.has_password || name.value.trim() !== cfg.username))))
				return notify('请填写学号和密码。', 'warning');
			if (save && (!seconds.value || !seconds.checkValidity() || (!!start.value !== !!end.value)))
				return notify('检测间隔需为 30 至 3600 秒。开始和结束时间请同时填写，或全部留空。', 'warning');
			if (save && (!resume.value || resume.value >= '23:30'))
				return notify('请填写早于 23:30 的恢复时间。', 'warning');
			var selected = days.filter(function(d) { return d.checked; }).map(function(d) { return d.value; }).join('');
			submitting = true;
			buttons.forEach(function(b) { b.disabled = true; });
			var call = save ? saveRPC(enabled.checked, name.value.trim(), password.value, Number(seconds.value),
				start.value, end.value, selected, action === 'login', night.checked, resume.value,
				holidays.value.trim()) : actionRPC(action);
			return call.then(function(result) {
				if (!result.queued)
					throw new Error(result.error || '未提交请求');
				if (save) {
					cfg.username = name.value.trim();
					cfg.has_password = !!cfg.username && (!!password.value || cfg.has_password);
					password.value = '';
					password.placeholder = cfg.has_password ? '已保存，留空不更改' : '输入校园网密码';
					notify('认证设置已保存。', 'info');
				}
			}).catch(function(err) {
				notify(err.message, 'error');
			}).then(function() {
				submitting = false;
				return refresh();
			});
		}

		buttons = [
			button('保存并登录', 'cbi-button-apply', function() { return submit('login'); }),
			button('保存设置', 'cbi-button-save', function() { return submit('save'); }),
			button('仅检测', 'cbi-button-action', function() { return submit('check'); }),
			button('下线', 'cbi-button-negative', function() {
				if (window.confirm('确认将当前校园网连接下线？下线后将暂停自动认证。'))
					return submit('logout');
			})
		];
		root.appendChild(E('div', { 'class': 'cbi-section' }, [
			E('h3', {}, [ '登录设置' ]),
			field('学号', name), field('密码', password, '更换学号时需要重新填写密码。关闭自动认证并清空学号后保存，可删除凭据。'),
			field('自动认证', enabled, '开启后按计划检测，发现登录页时自动登录。'),
			field('检测间隔（秒）', seconds), field('开始时间', start),
			field('结束时间', end, '两项留空为全天。结束早于开始时跨午夜，星期按路由器当前日期计算。'),
			field('运行星期', week, '全部取消勾选表示每天运行。')
		]));
		root.appendChild(E('div', { 'class': 'cbi-section' }, [
			E('h3', {}, [ '学校夜间断网' ]),
			field('23:30 暂停自动认证', night, '按次日判断。周五、周六晚及放假前一晚照常运行，不主动下线。'),
			field('恢复检测时间', resume, '默认 06:30。恢复后仍遵循上方的运行星期和时段。'),
			field('补充放假日期', holidays, '已内置 2026、2027 年全国放假日期。按放假当天填写，每行一个日期或一段连续日期，首尾均含。')
		]));
		root.appendChild(E('div', { 'class': 'cbi-page-actions', style: 'display:flex;flex-wrap:wrap;gap:.6em;justify-content:flex-end' }, buttons));
		display(data[0]);
		return root;
	}
});
