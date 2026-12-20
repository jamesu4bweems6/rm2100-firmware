'use strict';
'require view';
'require fs';
'require ui';
'require poll';

// 校园网多设备反检测与诊断页（campus-antidetect-v4）
// 文件名带版本号以绕过固件固定 mtime 导致的浏览器缓存；所有节点均经 E() 安全构造，避免直接 HTML 字符串拼接。
var CTL = '/usr/libexec/campus-antidetect/ctl';

var CHAIN_META = [
	[ 'ttl_postrouting',  'TTL / HopLimit 归一',    '对抗跃点数/多系统初始 TTL 混合检测（WAN 出向）' ],
	[ 'tcpts_strip',      'TCP Timestamp 剥离（实验）', 'SYN 剥离时间戳（注入 10+ 连续 NOP，仅排查时钟偏移时开）' ],
	[ 'ipid_postrouting', 'IP-ID 分片安全归一',      '仅对未分片包做全局递增或原子置零，对抗 IP-ID 熵检测' ],
	[ 'dscp_postrouting', 'DSCP 归一 CS0',          '擦除多设备 QoS 标记差异，保留 ECN' ],
	[ 'mss_clamp',        'TCP MSS 统一',           '消除不同系统 1400/1440/1460 MSS 指纹混合' ],
	[ 'ipv6_block',       'IPv6 转发显式阻断',      '防止终端静态/缓存 IPv6 绕过 NAT 泄漏地址与跳数' ],
	[ 'synrate',          '聚合 SYN 速率平滑',      '压平多设备并发新建连接突发曲线' ],
	[ 'flowcap',          '每主机并发流数上限',      '严格档：限制单终端并发会话数' ],
	[ 'leak_block',       '协议泄漏与 DoT 853 封锁', '阻断 DoT/NetBIOS/SMB/SSDP/mDNS/LLMNR/ICMP 时间戳' ],
	[ 'quic_block',       'QUIC UDP/443 快速回退',  '使用 reject 强制浏览器毫秒级回退 TCP TLS' ],
	[ 'doh_block',        '客户端 DoH IP 阻断',     '拦截直连公共 DoH 443 端口，迫使回到路由器 DNS' ],
	[ 'stun_block',       'STUN / WebRTC 阻断',     '严格档：阻断常见 STUN UDP 探测端口' ],
	[ 'dns_redirect',     'LAN DNS 53 重定向',      '劫持硬编码公共 DNS 到路由器 dnsmasq' ],
	[ 'ntp_redirect',     'LAN NTP 123 重定向',     '统一局域网校时源到路由器 ntpd' ],
	[ 'uaproxy_redirect', '明文 HTTP UA 重定向（实验）', '将外网明文 HTTP 转交 campus-uaproxy 改写（会重建 80/8080 TCP）' ]
];

function readStatus() {
	return fs.exec(CTL, [ 'status' ]).then(function(res) {
		if (res.code != 0)
			throw new Error(res.stderr || ('exit ' + res.code));
		return JSON.parse(res.stdout);
	});
}

function badge(level, text) {
	var colors = {
		ok:    'background:#e6f4ea;color:#137333;border:1px solid #a8dab5',
		warn:  'background:#fef7e0;color:#b06000;border:1px solid #fdd663',
		error: 'background:#fce8e6;color:#c5221f;border:1px solid #f6aea9',
		muted: 'background:#f1f3f4;color:#5f6368;border:1px solid #dadce0'
	};
	return E('span', {
		'style': 'display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;font-weight:600;' + (colors[level] || colors.muted)
	}, [ text ]);
}

function profileLabel(name) {
	if (name === 'compatible') return '兼容档';
	if (name === 'balanced') return '平衡推荐';
	if (name === 'strict') return '严格档';
	return '自定义';
}

function portalStateLabel(p) {
	if (!p || !p.state) return '未检测到状态文件';
	var labels = {
		online:        '已在线',
		cooldown:      '认证冷却/封禁期（切勿反复重试或更换 MAC）',
		offline:       '离线',
		night_pause:   '夜间暂停中',
		scheduled:     '非认证时段',
		disabled:      '自动认证已关闭',
		checking:      '正在检测门户',
		maintenance:   '校园网停机/维护时段',
		missing:       '未配置账号密码',
		expired:       '冷却已到期，待复核',
		other_account: '在线账号不匹配',
		unreachable:   '无法连接认证入口',
		unexpected:    '未识别到学校登录页',
		page_failed:   '登录页打开失败',
		bad_config:    '门户参数异常',
		not_desktop:   '非电脑版登录页',
		interactive:   '需要浏览器人工验证',
		binding:       '需要设备绑定',
		rejected:      '认证被拒绝',
		logout_failed: '下线未确认',
		bad_reply:     '认证响应无效（bad_reply）',
		error:         '认证服务异常'
	};
	return labels[p.state] || String(p.state);
}

function portalStateLevel(p) {
	if (!p || !p.state) return 'warn';
	if (p.state === 'online') return 'ok';
	if (p.state === 'disabled' || p.state === 'night_pause' || p.state === 'scheduled' ||
	    p.state === 'maintenance' || p.state === 'checking')
		return 'muted';
	if (p.state === 'cooldown' || p.state === 'bad_reply' || p.state === 'rejected' ||
	    p.state === 'error' || p.state === 'binding' || p.state === 'not_desktop' ||
	    p.state === 'bad_config' || p.state === 'unexpected' || p.state === 'page_failed' ||
	    p.state === 'unreachable' || p.state === 'logout_failed')
		return 'error';
	return 'warn';
}

function formatFamilies(fams) {
	if (!fams) return '暂无样本';
	var parts = [];
	[ 'Windows', 'Android', 'iOS', 'macOS', 'Linux', 'Other' ].forEach(function(k) {
		if (fams[k] > 0)
			parts.push(k + ': ' + fams[k]);
	});
	return parts.length ? parts.join(' / ') : '暂无样本';
}

function buildDiagnostics(st) {
	var cfg = st.config || {};
	var rt = st.runtime || {};
	var cnt = st.counters || {};
	var rows = [];

	// 1. 流卸载检查
	if (rt.fw_reload_pending) {
		rows.push({ level: 'error', name: '防火墙与流卸载', summary: '重载未成功', detail: '当前规则和流卸载状态可能与已保存设置不一致，等待重试。' });
	} else if (rt.flow_offloading || rt.flow_offloading_hw) {
		rows.push({
			level: 'error',
			name: '软件/硬件流卸载',
			summary: '已开启（高风险漏网）',
			detail: 'flow_offloading 开启后，已建立连接会绕过 nftables 的 TTL/IP-ID 规则。请点击「立即重新应用」强制关闭。'
		});
	} else {
		rows.push({
			level: 'ok',
			name: '软件/硬件流卸载',
			summary: '已关闭',
			detail: '防火墙配置中的软件和硬件流卸载均已关闭。'
		});
	}

	// 2. fw4guard 与告警检查
	if (rt.fw4guard_quarantined) {
		rows.push({
			level: 'error',
			name: '防火墙守卫（fw4guard）',
			summary: '存在被隔离规则',
			detail: '/etc/nftables.d.disabled 下有启动校验失败被隔离的规则，请查看 logread -e campus-fw4guard。'
		});
	} else if (rt.warning) {
		rows.push({
			level: 'warn',
			name: '规则校验提示',
			summary: '存在降级提醒',
			detail: rt.warning
		});
	} else {
		rows.push({
			level: 'ok',
			name: '防火墙守卫（fw4guard）',
			summary: '正常',
			detail: 'nftables 规则集校验通过，未发生隔离或降级。'
		});
	}

	// 3. L3/L4 核心链
	var ttlLoaded = cnt.ttl_postrouting && cnt.ttl_postrouting.loaded;
	var tsLoaded = cnt.tcpts_strip && cnt.tcpts_strip.loaded;
	var ipidLoaded = cnt.ipid_postrouting && cnt.ipid_postrouting.loaded;
	if (!cfg.enabled) {
		rows.push({ level: 'warn', name: 'L3/L4 网络与传输层', summary: '总开关已关闭', detail: '当前未启用任何防检测规则。' });
	} else if ((ttlLoaded || cfg.ttl_mode === '0') && (ipidLoaded || cfg.ipid_mode === 'off')) {
		rows.push({
			level: tsLoaded || !cfg.tcpts_strip ? 'ok' : 'warn',
			name: 'L3/L4 网络与传输层',
			summary: '已生效（TTL=' + cfg.ttl_mode + '，IP-ID=' + cfg.ipid_mode + '）',
			detail: 'TTL 命中 ' + ((cnt.ttl_postrouting && cnt.ttl_postrouting.packets) || 0) + ' 包，IP-ID 命中 ' + ((cnt.ipid_postrouting && cnt.ipid_postrouting.packets) || 0) + ' 包' + (cfg.tcpts_strip ? ('，TCP-TS 剥离命中 ' + ((cnt.tcpts_strip && cnt.tcpts_strip.packets) || 0) + ' 包。') : '（已关闭 SYN 剥离以避免连续 NOP 指纹）。')
		});
	} else {
		rows.push({
			level: 'error',
			name: 'L3/L4 网络与传输层',
			summary: '核心链未加载',
			detail: 'TTL 或 IP-ID 规则链未出现在当前 inet fw4 表中，请点「立即重新应用」。'
		});
	}

	// 4. 明文 HTTP UA 改写（实验项）
	var uaRedirect = cnt.uaproxy_redirect && cnt.uaproxy_redirect.loaded;
	if (uaRedirect && !rt.uaproxy_running) {
		rows.push({ level: 'error', name: '明文 HTTP UA 改写', summary: '重定向仍在，代理未监听', detail: '明文 HTTP 可能暂时中断，请检查防火墙重载状态。' });
	} else if (!cfg.enabled || !cfg.ua_rewrite) {
		rows.push({ level: 'muted', name: '明文 HTTP UA 改写', summary: '未开启（默认）', detail: '默认关闭以避免透明代理重建 80/8080 连接暴露 Linux 协议栈；仅在怀疑明文 HTTP UA 触发多设备限制时按需开启。' });
	} else if (!rt.uaproxy_installed) {
		rows.push({ level: 'error', name: '明文 HTTP UA 改写', summary: '缺少程序', detail: '未找到 /usr/sbin/campus-uaproxy，请刷入完整 v2.18.0 固件。' });
	} else if (!rt.uaproxy_running) {
		rows.push({ level: 'warn', name: '明文 HTTP UA 改写', summary: '进程未运行（已自动跳过重定向防断流）', detail: '请点击「立即重新应用」拉起 campus-uaproxy。' });
	} else {
		var us = rt.uaproxy_stats || {};
		rows.push({
			level: uaRedirect ? 'ok' : 'warn',
			name: '明文 HTTP UA 改写',
			summary: uaRedirect ? ('运行中（已改写 ' + (us.http_rewritten || 0) + ' 次）') : '进程在线但重定向链未加载',
			detail: '透传非 HTTP ' + (us.passthrough || 0) + ' 连接；捕获 ' + (us.unique_uas || 0) + ' 种原始 UA（' + formatFamilies(us.ua_families) + '）。'
		});
	}

	// 5. DNS 与上游 DoH
	if (rt.dns_reload_pending || (rt.dnsmasq_noresolv && !rt.doh_healthy)) {
		rows.push({ level: 'error', name: 'DNS 与上游加密 DoH', summary: 'DNS 上游未确认可用', detail: '请检查 dnsmasq 配置和代理状态，普通 DNS 回退尚未确认。' });
	} else if (!cfg.enabled) {
		rows.push({ level: 'muted', name: 'DNS 与上游加密 DoH', summary: '总开关已关闭', detail: '当前未启用任何 DNS 反检测规则。' });
	} else if (!cfg.upstream_doh) {
		rows.push({
			level: 'ok',
			name: 'DNS 与上游加密 DoH',
			summary: cfg.doh_block ? '客户端 DoH 已拦，上游为校园 DNS' : '53 重定向，放行客户端 DoH（默认）',
			detail: '当前 WAN DNS：' + ((rt.wan_dns && rt.wan_dns.length) ? rt.wan_dns.join(', ') : '未获取') + '。默认直连校园网 DNS 且放行客户端 DoH，避免代理/VPN 或浏览器触发 DoH 重试与明文 DNS 风暴。'
		});
	} else if (!rt.doh_installed) {
		rows.push({ level: 'warn', name: 'DNS 与上游加密 DoH', summary: '未安装 https-dns-proxy', detail: '已回退普通上游 DNS 以防断网。' });
	} else if (rt.doh_healthy && rt.dnsmasq_noresolv) {
		rows.push({
			level: 'ok',
			name: 'DNS 与上游加密 DoH',
			summary: '已加密转发（' + cfg.upstream_doh_provider + '）',
			detail: '校内例外域（' + (cfg.doh_bypass_domains || '无') + '）直连 WAN DNS：' + ((rt.wan_dns && rt.wan_dns.length) ? rt.wan_dns.join(', ') : '待获取') + '。'
		});
	} else {
		rows.push({
			level: 'warn',
			name: 'DNS 与上游加密 DoH',
			summary: 'DoH 暂不可用，使用普通 DNS',
			detail: '后台会在恢复期按退避间隔检查本地代理，解析恢复后自动切回。'
		});
	}

	// 6. 门户与终端
	var clients = st.clients || [];
	var portal = st.portal;
	// ctl 读取的是最近一次结果。关闭自动认证后，后台可能一直没有新的检测。
	var now = typeof st.now === 'number' ? st.now : Math.floor(Date.now() / 1000);
	if (portal && portal.state === 'cooldown' && typeof portal.until === 'number' && portal.until <= now)
		portal = { state: 'expired' };
	rows.push({
		level: portalStateLevel(portal),
		name: '在线终端与认证状态',
		summary: 'DHCP 在线 ' + clients.length + ' 台 ｜ 认证：' + portalStateLabel(portal),
		detail: clients.length
			? clients.slice(0, 8).map(function(c) { return (c.host || '未知主机') + '(' + c.ip + ')'; }).join('、') + (clients.length > 8 ? ' 等' : '')
			: '当前无 DHCP 租约记录（或终端使用静态 IP）。'
	});

	return rows;
}

return view.extend({
	load: function() {
		return L.resolveDefault(readStatus(), null);
	},

	execAction: function(args, msgOk, btn) {
		var self = this;
		if (btn) btn.disabled = true;
		return fs.exec(CTL, args).then(function(res) {
			if (res.code != 0)
				throw new Error(res.stderr || ('退出码 ' + res.code));
			ui.addNotification(null, E('p', {}, [ msgOk ]), 'info');
			return self.refresh(true);
		}).catch(function(err) {
			ui.addNotification(null, E('p', {}, [ '操作失败：' + (err.message || err) ]), 'error');
		}).then(function() {
			if (btn) btn.disabled = false;
		});
	},

	renderDiagnosticsBox: function(st) {
		if (!st)
			return E('p', {}, [ '无法读取状态，请确认已安装 /usr/libexec/campus-antidetect/ctl。' ]);
		var rows = buildDiagnostics(st);
		return E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, [ '检查项' ]),
				E('th', { 'class': 'th' }, [ '状态' ]),
				E('th', { 'class': 'th' }, [ '实时详情与线索' ])
			])
		].concat(rows.map(function(r) {
			return E('tr', { 'class': 'tr' }, [
				E('td', { 'class': 'td', 'style': 'font-weight:600;white-space:nowrap' }, [ r.name ]),
				E('td', { 'class': 'td', 'style': 'white-space:nowrap' }, [ badge(r.level, r.summary) ]),
				E('td', { 'class': 'td' }, [ r.detail ])
			]);
		})));
	},

	renderCountersBox: function(st) {
		if (!st)
			return E('p', {}, [ '暂无规则计数。' ]);
		var cnt = st.counters || {};
		return E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, [ '规则链' ]),
				E('th', { 'class': 'th' }, [ '状态' ]),
				E('th', { 'class': 'th' }, [ '已命中数据包' ]),
				E('th', { 'class': 'th' }, [ '对抗的检测手段' ])
			])
		].concat(CHAIN_META.map(function(m) {
			var info = cnt[m[0]] || { loaded: false, packets: 0 };
			return E('tr', { 'class': 'tr' }, [
				E('td', { 'class': 'td', 'style': 'font-weight:600' }, [ m[1] ]),
				E('td', { 'class': 'td' }, [ info.loaded ? badge('ok', '已加载') : badge('muted', '未启用') ]),
				E('td', { 'class': 'td', 'style': 'font-family:monospace' }, [ String(info.packets || 0) ]),
				E('td', { 'class': 'td' }, [ m[2] ])
			]);
		})));
	},

	fillForm: function(cfg) {
		if (!cfg || !this.inputs) return;
		var inp = this.inputs;
		var setCheck = function(k) { if (inp[k]) inp[k].checked = !!cfg[k]; };
		var setVal = function(k) { if (inp[k]) inp[k].value = cfg[k] != null ? String(cfg[k]) : ''; };

		[ 'enabled', 'tcpts_strip', 'dscp_normalize', 'mss_clamp', 'disable_offload',
		  'ipv6_block', 'quic_block', 'leak_block', 'ntp_redirect', 'dns_redirect',
		  'doh_block', 'upstream_doh', 'ua_rewrite', 'ua_strip_ch',
		  'synrate_enable', 'flowcap_enable', 'stun_block', 'igmp_block' ].forEach(setCheck);

		[ 'ttl_mode', 'ipid_mode', 'upstream_doh_provider', 'doh_bypass_domains',
		  'ua_preset', 'ua_custom', 'ua_ports', 'ua_listen_port',
		  'synrate_limit', 'synrate_burst', 'flowcap_limit' ].forEach(setVal);

		if (this.profileBadge)
			this.profileBadge.textContent = '当前档位：' + profileLabel(cfg.profile);
		this.updateCustomVisibility();
	},

	updateCustomVisibility: function() {
		if (this.customUaRow && this.inputs && this.inputs.ua_preset)
			this.customUaRow.style.display = this.inputs.ua_preset.value === 'custom' ? '' : 'none';
	},

	collectConfigureArgs: function() {
		var inp = this.inputs;
		var args = [ 'configure' ];
		var addCheck = function(k) { args.push(k + '=' + (inp[k].checked ? '1' : '0')); };
		var addVal = function(k) { args.push(k + '=' + inp[k].value.trim()); };

		[ 'enabled', 'tcpts_strip', 'dscp_normalize', 'mss_clamp', 'disable_offload',
		  'ipv6_block', 'quic_block', 'leak_block', 'ntp_redirect', 'dns_redirect',
		  'doh_block', 'upstream_doh', 'ua_rewrite', 'ua_strip_ch',
		  'synrate_enable', 'flowcap_enable', 'stun_block', 'igmp_block' ].forEach(addCheck);

		[ 'ttl_mode', 'ipid_mode', 'upstream_doh_provider', 'doh_bypass_domains',
		  'ua_preset', 'ua_custom', 'ua_ports', 'ua_listen_port',
		  'synrate_limit', 'synrate_burst', 'flowcap_limit' ].forEach(addVal);

		return args;
	},

	makeRow: function(label, control, desc) {
		return E('div', { 'class': 'cbi-value' }, [
			E('label', { 'class': 'cbi-value-title' }, [ label ]),
			E('div', { 'class': 'cbi-value-field' }, [
				control,
				desc ? E('div', { 'class': 'cbi-value-description' }, [ desc ]) : ''
			])
		]);
	},

	makeCheckbox: function(key, text) {
		var el = E('input', { 'type': 'checkbox', 'id': 'ad_' + key });
		this.inputs[key] = el;
		return E('label', { 'style': 'display:inline-flex;align-items:center;gap:6px;cursor:pointer' }, [ el, text ]);
	},

	makeSelect: function(key, options, onChange) {
		var el = E('select', { 'class': 'cbi-input-select', 'id': 'ad_' + key });
		options.forEach(function(o) {
			el.appendChild(E('option', { 'value': o[0] }, [ o[1] ]));
		});
		if (onChange)
			el.addEventListener('change', onChange);
		this.inputs[key] = el;
		return el;
	},

	makeText: function(key, placeholder, width) {
		var el = E('input', {
			'type': 'text',
			'class': 'cbi-input-text',
			'id': 'ad_' + key,
			'placeholder': placeholder || '',
			'style': width ? ('width:' + width) : ''
		});
		this.inputs[key] = el;
		return el;
	},

	refresh: function(syncForm) {
		var self = this;
		return L.resolveDefault(readStatus(), null).then(function(st) {
			if (self.diagBox)
				self.diagBox.replaceChildren(self.renderDiagnosticsBox(st));
			if (self.counterBox)
				self.counterBox.replaceChildren(self.renderCountersBox(st));
			if (syncForm && st && st.config)
				self.fillForm(st.config);
		});
	},

	render: function(st) {
		var self = this;
		this.inputs = {};

		this.diagBox = E('div', {}, [ this.renderDiagnosticsBox(st) ]);
		this.counterBox = E('div', {}, [ this.renderCountersBox(st) ]);
		this.profileBadge = E('span', { 'style': 'font-weight:600;margin-right:12px' }, [
			'当前档位：' + profileLabel(st && st.config ? st.config.profile : '')
		]);

		var profileBar = E('div', { 'style': 'display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0 14px' }, [
			this.profileBadge,
			E('button', {
				'class': 'btn cbi-button',
				'click': function(ev) { return self.execAction([ 'profile', 'compatible' ], '已切换到「兼容档」并重新应用规则。', ev.currentTarget); }
			}, [ '兼容档（最少误伤）' ]),
			E('button', {
				'class': 'btn cbi-button cbi-button-apply',
				'click': function(ev) { return self.execAction([ 'profile', 'balanced' ], '已切换到「平衡推荐档」（纯网络层安全基线）。', ev.currentTarget); }
			}, [ '平衡推荐（默认）' ]),
			E('button', {
				'class': 'btn cbi-button cbi-button-negative',
				'click': function(ev) { return self.execAction([ 'profile', 'strict' ], '已切换到「严格档」（已开启透明代理、上游 DoH、TS 剥离与流数/STUN/IGMP 限制）。', ev.currentTarget); }
			}, [ '严格档（实验排查）' ]),
			E('button', {
				'class': 'btn cbi-button cbi-button-action',
				'click': function(ev) { return self.execAction([ 'apply' ], '已重新校验并应用全部反检测规则与服务。', ev.currentTarget); }
			}, [ '立即重新应用' ]),
			E('button', {
				'class': 'btn cbi-button',
				'click': function() { return self.refresh(false); }
			}, [ '刷新状态' ])
		]);

		this.customUaRow = this.makeRow(
			'自定义 User-Agent',
			this.makeText('ua_custom', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) ...', '100%'),
			'仅支持可见 ASCII 单行字符，留空时回退为默认 Windows Chrome UA。'
		);

		var formBox = E('div', { 'class': 'cbi-section' }, [
			E('h3', {}, [ '分层反检测开关与参数' ]),
			E('div', { 'class': 'cbi-section-descr' }, [
				'修改下方选项后点底部的「保存并应用」。自动刷新只更新状态与计数，不会覆盖正在编辑的表单。'
			]),
			this.makeRow('总开关', this.makeCheckbox('enabled', '启用校园网多设备反检测套件')),

			E('h4', { 'style': 'margin-top:16px' }, [ '1. 网络层与传输层（L3 / L4）' ]),
			this.makeRow('WAN 出向 TTL / HopLimit', this.makeSelect('ttl_mode', [
				[ '128', '128（Windows 指纹，推荐）' ],
				[ '64',  '64（Linux / macOS / Android 指纹）' ],
				[ '0',   '关闭（不修改 TTL）' ]
			]), '仅修改 WAN 出方向流量，不干扰 LAN 局域网。'),
			this.makeRow('IP-ID 归一策略', this.makeSelect('ipid_mode', [
				[ 'inc',  '分片安全全局递增（Windows 风格，推荐）' ],
				[ 'zero', 'RFC 6864 原子包置零（仅 DF=1 且未分片）' ],
				[ 'off',  '关闭' ]
			]), '已显式跳过分片包，避免破坏 IPv4 分片重组。'),
			this.makeRow('TCP Timestamp 剥离', this.makeCheckbox('tcpts_strip', '在 WAN 出向 SYN 上剥离 TCP Timestamp 选项（实验项，默认关）'), '路由器自身已通过 sysctl 干净关闭 tcp_timestamps；对转发流使用 nft 剥离会原地填入 10+ 连续 NOP 字节，可能被部分校园网 DPI 反判为中间盒改包，仅在怀疑多设备时钟偏移检测时开启。'),
			this.makeRow('TCP MSS 统一', this.makeCheckbox('mss_clamp', '统一 clamp SYN MSS 到路径 MTU'), '消除 Windows(1460) / iOS(1440) / Android(1400-1440) 混合指纹。'),
			this.makeRow('DSCP 归一', this.makeCheckbox('dscp_normalize', '出方向 DSCP 统一置零（CS0，保留 ECN）')),
			this.makeRow('强制关闭流卸载', this.makeCheckbox('disable_offload', '保持 flow_offloading 与 flow_offloading_hw 关闭'), '开启流卸载会让已建立连接绕过全部 nftables 反检测规则。'),
			this.makeRow('IPv6 出网阻断', this.makeCheckbox('ipv6_block', '显式丢弃 LAN → WAN IPv6 转发并关闭 LAN RA/DHCPv6'), '避免设备通过静态或缓存 IPv6 地址绕过 NAT 暴露多设备。'),

			E('h4', { 'style': 'margin-top:16px' }, [ '2. DNS、DoH 拦截与上游加密 DNS' ]),
			this.makeRow('强制 LAN DNS 重定向', this.makeCheckbox('dns_redirect', '劫持 LAN 53 端口 TCP/UDP 到路由器 dnsmasq')),
			this.makeRow('拦截客户端 DoH / 私密中继', this.makeCheckbox('doh_block', '拦截常见公共 DoH 域名与解析器 443 端口，下发 Firefox/iCloud 禁用金丝雀（默认关）'), '仅在确认终端绕过路由器 DNS 暴露多系统时开启；若电脑或手机使用代理/VPN 客户端，请保持关闭，否则会阻断其 DoH 并引发高并发重试与校园 DNS 风暴。'),
			this.makeRow('路由器上游加密 DNS（DoH）', this.makeCheckbox('upstream_doh', '启用 https-dns-proxy 加密路由器出站 DNS 查询（实验项，默认关）'), '开启后会绕过校园网 DNS，部分校园网网关会把「无校内 DNS 解析 + 直连公网 DoH」识别为代理行为；仅在怀疑上游明文 DNS 识别多系统域名时按需开启。'),
			this.makeRow('上游 DoH 服务商', this.makeSelect('upstream_doh_provider', [
				[ 'alidns',     '阿里 DNS（dns.alidns.com，单上游推荐）' ],
				[ 'dnspod',     '腾讯 DNSPod（doh.pub，单上游）' ],
				[ 'cn',         '阿里 DNS + 腾讯 DNSPod 双上游（高冗余，连接数翻倍）' ],
				[ 'cloudflare', 'Cloudflare（cloudflare-dns.com）' ]
			])),
			this.makeRow('校园网直连例外域名', this.makeText('doh_bypass_domains', 'edu.cn', '360px'), '空格或逗号分隔。开启上游 DoH 时，匹配域名直连 WAN DHCP 分配的校园 DNS。'),

			E('h4', { 'style': 'margin-top:16px' }, [ '3. 明文 HTTP User-Agent 统一改写（campus-uaproxy，实验项）' ]),
			this.makeRow('透明 HTTP UA 改写', this.makeCheckbox('ua_rewrite', '拦截 LAN → WAN 明文 HTTP 并将 User-Agent 统一伪装为单系统（实验项，默认关）'), '透明代理会由路由器 Linux 协议栈重新发起 80/8080 连接，与终端原生 443 连接并存时可能在单设备下暴露双 OS 协议栈；仅在确认校方靠明文 HTTP UA 检出多设备时按需开启。'),
			this.makeRow('UA 伪装预设', this.makeSelect('ua_preset', [
				[ 'windows', 'Windows 10/11 Chrome 桌面版（与 TTL=128 一致，推荐）' ],
				[ 'macos',   'macOS Chrome 桌面版（与 TTL=64 配套）' ],
				[ 'fff',     '经典 UA2F 等长 F 掩码模式（兼容老旧检测）' ],
				[ 'custom',  '自定义 User-Agent' ]
			], L.bind(this.updateCustomVisibility, this))),
			this.customUaRow,
			this.makeRow('剥离明文客户端提示头', this.makeCheckbox('ua_strip_ch', '移除明文 HTTP 中的 Sec-CH-UA* 与 X-Requested-With'), '防止 Android WebView / Chrome 在明文请求中泄漏 App 包名或移动平台标记。'),
			this.makeRow('监听与拦截端口', E('div', { 'style': 'display:flex;gap:8px;flex-wrap:wrap;align-items:center' }, [
				E('span', {}, [ '拦截端口：' ]),
				this.makeText('ua_ports', '80 8080', '160px'),
				E('span', {}, [ '本地代理端口：' ]),
				this.makeText('ua_listen_port', '10880', '90px')
			]), '开启透明 UA 改写时拦截的外网 TCP 端口；非 HTTP 流量自动透传。'),

			E('h4', { 'style': 'margin-top:16px' }, [ '4. 协议卫生、速率平滑与严格档选项' ]),
			this.makeRow('QUIC 快速回退', this.makeCheckbox('quic_block', '拒绝 LAN → WAN UDP/443（QUIC/HTTP3）'), '强制浏览器快速回退 TCP TLS，减少 UDP+TCP 混合特征。'),
			this.makeRow('发现协议与 DoT 853 封锁', this.makeCheckbox('leak_block', '丢弃 DoT(853)、NetBIOS/SMB、SSDP/mDNS/LLMNR 与 ICMP 时间戳')),
			this.makeRow('LAN NTP 重定向', this.makeCheckbox('ntp_redirect', '将局域网 UDP/123 重定向到路由器 ntpd')),
			this.makeRow('聚合 SYN 速率上限', E('div', { 'style': 'display:flex;gap:8px;flex-wrap:wrap;align-items:center' }, [
				this.makeCheckbox('synrate_enable', '启用'),
				E('span', {}, [ '速率(包/秒)：' ]),
				this.makeText('synrate_limit', '40', '70px'),
				E('span', {}, [ '突发：' ]),
				this.makeText('synrate_burst', '100', '70px')
			]), '压平多设备同时打开网页时的 SYN 突发叠加。'),
			this.makeRow('每主机并发连接数上限', E('div', { 'style': 'display:flex;gap:8px;flex-wrap:wrap;align-items:center' }, [
				this.makeCheckbox('flowcap_enable', '启用（严格档）'),
				E('span', {}, [ '上限：' ]),
				this.makeText('flowcap_limit', '300', '80px')
			]), '若目标内核不支持动态 ct count 集合，应用时会自动安全降级跳过。'),
			this.makeRow('STUN / WebRTC 阻断', this.makeCheckbox('stun_block', '丢弃外网 UDP 3478/5349/19302（严格档，可能影响部分 P2P 语音/视频）')),
			this.makeRow('IGMP 出向阻断', this.makeCheckbox('igmp_block', '丢弃外网 IGMP 多播报告（严格档，不使用校园 IPTV 时可开）')),

			E('div', { 'class': 'cbi-page-actions', 'style': 'margin-top:16px' }, [
				E('button', {
					'class': 'btn cbi-button cbi-button-save',
					'click': function(ev) {
						return self.execAction(self.collectConfigureArgs(), '配置已保存并通过校验生效。', ev.currentTarget);
					}
				}, [ '保存并应用' ])
			])
		]);

		if (st && st.config)
			this.fillForm(st.config);

		poll.add(L.bind(function() { return this.refresh(false); }, this), 10);

		return E([], [
			E('h2', { 'name': 'content' }, [ '校园网防检测与诊断' ]),
			E('div', { 'class': 'cbi-map-descr' }, [
				'默认启用纯网络层防检测基线，不开启透明代理、上游 DoH 与 SYN 时间戳改包，避免在单设备下反而暴露代理或中间盒特征。按需开启进阶项后，后台会在代理异常时自动安全回退，稳态下不再高频轮询外部地址。'
			]),
			E('div', { 'class': 'cbi-section' }, [
				E('h3', {}, [ '实时漏网自检与运行状态' ]),
				profileBar,
				this.diagBox
			]),
			formBox,
			E('div', { 'class': 'cbi-section' }, [
				E('h3', {}, [ '实时规则命中计数' ]),
				this.counterBox
			]),
			E('div', { 'class': 'cbi-section' }, [
				E('h3', {}, [ '未知检测方式逐层排查指引' ]),
				E('ol', { 'style': 'margin:8px 0 0 20px;line-height:1.7' }, [
					E('li', {}, [ '先确认上方自检表正常：尤其是「软件/硬件流卸载」必须关闭、「fw4guard」未隔离规则、TTL 与 IP-ID 计数在增长。' ]),
					E('li', {}, [ '默认「平衡推荐」只启用纯网络层卫生规则，先单台电脑验证稳定不封禁，再接入第二台设备测试。' ]),
					E('li', {}, [ '仅在多设备同时在线仍被限制时，再逐项单独试开「透明 HTTP UA 改写」「上游加密 DNS」或「TCP Timestamp 剥离」（切勿一次性全开，以便定位哪一项在当前校园网会产生反作用；冷却期内不要反复重试或频繁换 MAC）。' ]),
					E('li', {}, [ '若纯 HTTPS/微信使用仍被踢，说明校方可能已启用 TLS 指纹（JA3/JA4）或私有协议深度检测，需配合外部加密隧道分流（详见仓库 docs/anti-detection-reference.md）。' ])
				])
			])
		]);
	},

	handleSave: null,
	handleSaveApply: null,
	handleReset: null
});
