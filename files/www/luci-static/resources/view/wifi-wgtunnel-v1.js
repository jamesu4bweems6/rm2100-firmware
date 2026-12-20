'use strict';
'require view';
'require fs';
'require ui';
'require poll';

// WiFi 加密隧道管理页（wifi-wgtunnel-v1）
// 让指定 Wi-Fi SSID 的全部外网流量和 DNS 透明走 WireGuard 加密隧道（例如国内轻量云/家里宽带），
// 同时保持有线电脑直连校园网与局域网（管理后台、邻传、同网段互访）畅通。
// 文件名带版本号以绕过固件固定 mtime 导致的浏览器缓存；所有节点均经 E() 安全构造。
var CTL = '/usr/libexec/wifi-wgtunnel/ctl';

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

function formatBytes(n) {
	var v = Number(n) || 0;
	if (v < 1024) return v + ' B';
	if (v < 1024 * 1024) return (v / 1024).toFixed(1) + ' KB';
	if (v < 1024 * 1024 * 1024) return (v / (1024 * 1024)).toFixed(2) + ' MB';
	return (v / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
}

function formatHandshake(age, latest) {
	if (!latest || age == null || age < 0)
		return '尚未握手';
	if (age < 60)
		return age + ' 秒前';
	if (age < 3600)
		return Math.floor(age / 60) + ' 分钟前';
	return Math.floor(age / 3600) + ' 小时前';
}

function isIpv4(str) {
	var m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(str || '');
	if (!m) return false;
	for (var i = 1; i <= 4; i++) {
		var n = Number(m[i]);
		if (n < 0 || n > 255) return false;
	}
	return true;
}

function parseWgConf(text) {
	var fields = {};
	var warnings = [];
	var section = '';
	var seenPeer = false;
	var lines = String(text || '').split(/\r?\n/);

	for (var i = 0; i < lines.length; i++) {
		var raw = lines[i].replace(/#.*$/, '').trim();
		if (!raw) continue;
		var sec = /^\[([^\]]+)\]$/.exec(raw);
		if (sec) {
			section = sec[1].trim().toLowerCase();
			if (section === 'peer') {
				if (seenPeer)
					return { fields: {}, warnings: [], error: '检测到多个 [Peer]，请只保留要使用的一个 [Peer] 后重新导入。' };
				seenPeer = true;
			}
			continue;
		}
		var eq = raw.indexOf('=');
		if (eq < 1) continue;
		var key = raw.slice(0, eq).trim().toLowerCase();
		var val = raw.slice(eq + 1).trim();
		if (!val) continue;

		if (section === 'interface') {
			if (key === 'privatekey') {
				fields.private_key = val;
			} else if (key === 'address') {
				var addrs = val.split(',');
				var pickedAddr = '';
				for (var a = 0; a < addrs.length; a++) {
					var item = addrs[a].trim();
					var ipPart = item.split('/')[0];
					if (isIpv4(ipPart)) {
						pickedAddr = item.indexOf('/') >= 0 ? item : (ipPart + '/32');
						break;
					}
				}
				if (pickedAddr)
					fields.address = pickedAddr;
				else
					warnings.push('Address 中未找到 IPv4 地址，已忽略');
			} else if (key === 'dns') {
				var dnsItems = val.split(',');
				var pickedDns = '';
				for (var d = 0; d < dnsItems.length; d++) {
					var dItem = dnsItems[d].trim();
					if (isIpv4(dItem)) {
						pickedDns = dItem;
						break;
					}
				}
				if (pickedDns)
					fields.tunnel_dns = pickedDns;
			} else if (key === 'mtu') {
				if (/^\d+$/.test(val))
					fields.mtu = val;
			}
		} else if (section === 'peer') {
			if (key === 'publickey') {
				fields.peer_public_key = val;
			} else if (key === 'presharedkey') {
				fields.preshared_key = val;
			} else if (key === 'persistentkeepalive') {
				if (/^\d+$/.test(val))
					fields.keepalive = val;
			} else if (key === 'endpoint') {
				if (val.charAt(0) === '[') {
					warnings.push('暂不支持 IPv6 Endpoint，请填写 IPv4 或域名');
				} else {
					var lastColon = val.lastIndexOf(':');
					if (lastColon > 0 && /^\d+$/.test(val.slice(lastColon + 1))) {
						fields.endpoint_host = val.slice(0, lastColon).trim();
						fields.endpoint_port = val.slice(lastColon + 1).trim();
					} else {
						warnings.push('无法解析 Endpoint 端口：' + val);
					}
				}
			}
		}
	}
	if (seenPeer && !fields.peer_public_key)
		return { fields: {}, warnings: warnings, error: '缺少 [Peer] PublicKey，未导入任何字段。' };
	return { fields: fields, warnings: warnings };
}

function deriveServerSubnet(clientAddress) {
	var ip = String(clientAddress || '10.66.66.2/32').split('/')[0];
	if (!isIpv4(ip)) return { serverCidr: '10.66.66.1/24', clientCidr: '10.66.66.2/32' };
	var parts = ip.split('.');
	var last = parts[3] === '1' ? '254' : '1';
	return {
		serverCidr: parts[0] + '.' + parts[1] + '.' + parts[2] + '.' + last + '/24',
		clientCidr: ip + '/32'
	};
}

function buildServerConfigSnippet(cfg) {
	var c = cfg || {};
	var port = c.endpoint_port || 51820;
	var pub = c.public_key || '<请先点击上方“生成新密钥对”获取路由器公钥>';
	var sub = deriveServerSubnet(c.address);
	var lines = [
		'# 国内 VPS / 服务端 /etc/wireguard/wg0.conf 参考配置',
		'[Interface]',
		'Address = ' + sub.serverCidr,
		'ListenPort = ' + port,
		'PrivateKey = <服务端私钥，在 VPS 上执行 wg genkey 生成>',
		'PostUp = sysctl -w net.ipv4.ip_forward=1; IF=$(ip route show default | awk \'{print $5; exit}\'); iptables -t nat -A POSTROUTING -s ' + sub.serverCidr + ' -o "$IF" -j MASQUERADE; iptables -A FORWARD -i %i -j ACCEPT; iptables -A FORWARD -o %i -m state --state RELATED,ESTABLISHED -j ACCEPT; iptables -t mangle -A FORWARD -o %i -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu',
		'PostDown = IF=$(ip route show default | awk \'{print $5; exit}\'); iptables -t nat -D POSTROUTING -s ' + sub.serverCidr + ' -o "$IF" -j MASQUERADE; iptables -D FORWARD -i %i -j ACCEPT; iptables -D FORWARD -o %i -m state --state RELATED,ESTABLISHED -j ACCEPT; iptables -t mangle -D FORWARD -o %i -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu',
		'',
		'[Peer]',
		'# RM2100 路由器（Wi-Fi 加密隧道客户端）',
		'PublicKey = ' + pub,
		'AllowedIPs = ' + sub.clientCidr
	];
	if (c.has_preshared_key)
		lines.push('PresharedKey = <与路由器填写一致的预共享密钥>');
	return lines.join('\n');
}

function copyText(text) {
	if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText) {
		return navigator.clipboard.writeText(text).then(function() { return true; }).catch(function() {
			return fallbackCopy(text);
		});
	}
	return Promise.resolve(fallbackCopy(text));
}

function fallbackCopy(text) {
	try {
		var ta = document.createElement('textarea');
		ta.value = text;
		ta.setAttribute('readonly', '');
		ta.style.position = 'fixed';
		ta.style.opacity = '0';
		document.body.appendChild(ta);
		ta.select();
		var ok = document.execCommand('copy');
		document.body.removeChild(ta);
		return !!ok;
	} catch (e) {
		return false;
	}
}

function buildOverviewRows(st) {
	var cfg = (st && st.config) || {};
	var rt = (st && st.runtime) || {};
	var ssids = (st && st.ssids) || [];
	var selected = ssids.filter(function(s) { return !!s.tunneled; });
	var allMarked = cfg.enabled && rt.config_ready && !rt.net_pending && !rt.fw_pending && !rt.wifi_pending && rt.bridge_active &&
		selected.length > 0 && selected.every(function(s) { return s.active; }) &&
		!ssids.some(function(s) { return s.unexpected; });
	var protectedWifi = allMarked && rt.killswitch_active;
	var rows = [];

	// 1. 隧道连接状态
	if (!rt.wg_installed) {
		rows.push({
			level: 'error',
			name: 'WireGuard 隧道',
			summary: '未安装 wireguard-tools',
			detail: '固件缺少 wg 工具，请刷入完整 v2.18.0 或更高版本固件。'
		});
	} else if (rt.net_pending || rt.fw_pending) {
		rows.push({
			level: 'error',
			name: 'WireGuard 隧道',
			summary: rt.net_pending ? '网络配置待重新应用' : '防火墙重载待重试',
			detail: '运行中的接口可能仍在使用旧配置。请先重新应用，确认成功后再测试或换钥。'
		});
	} else if (!cfg.enabled) {
		rows.push({
			level: 'muted',
			name: 'WireGuard 隧道',
			summary: '未启用',
			detail: '当前所有 Wi-Fi 与有线设备均直连校园网；填好服务端参数并勾选“启用隧道”后生效。'
		});
	} else if (!rt.config_ready) {
		rows.push({
			level: 'warn',
			name: 'WireGuard 隧道',
			summary: '配置不完整',
			detail: '请填全本机私钥、隧道地址、服务端公钥与服务端地址。'
		});
	} else if (!rt.iface_up) {
		rows.push({
			level: 'error',
			name: 'WireGuard 隧道',
			summary: '接口未启动',
			detail: 'wgtunnel 接口尚未拉起，请点击“立即重新应用”并检查日志。'
		});
	} else if (rt.handshake_age >= 0 && rt.handshake_age <= 180) {
		rows.push({
			level: 'ok',
			name: 'WireGuard 隧道',
			summary: '已握手连接（' + formatHandshake(rt.handshake_age, rt.latest_handshake) + '）',
			detail: '对端 ' + (rt.endpoint || (cfg.endpoint_host + ':' + cfg.endpoint_port)) +
				' ｜ 累计收 ' + formatBytes(rt.rx_bytes) + ' / 发 ' + formatBytes(rt.tx_bytes) + '。'
		});
	} else if (rt.handshake_age > 180) {
		rows.push({
			level: 'warn',
			name: 'WireGuard 隧道',
			summary: '握手已过期（' + formatHandshake(rt.handshake_age, rt.latest_handshake) + '）',
			detail: '长时间未收到对端回包，请确认 VPS 运行正常、校园网已在线且未封禁目标 UDP 端口。'
		});
	} else {
		rows.push({
			level: 'warn',
			name: 'WireGuard 隧道',
			summary: '等待首次握手',
			detail: '接口 wgtunnel 已启动，等待与 ' + (cfg.endpoint_host || '-') + ':' + (cfg.endpoint_port || 51820) +
				' 握手；请点“测试隧道连通性”排查密钥、VPS 防火墙 UDP 放行或尝试更换 UDP 端口（如 443/1194/51820）。'
		});
	}

	// 2. Wi-Fi 策略路由与网桥分流
	if (rt.fw_pending || rt.net_pending) {
		rows.push({
			level: 'error',
			name: 'Wi-Fi 策略分流',
			summary: rt.fw_pending ? '防火墙重载待重试' : '网络配置待重新应用',
			detail: '运行中的规则与保存的设置可能不同，请检查日志并点击“立即重新应用”。'
		});
	} else if (!cfg.enabled || !rt.config_ready) {
		rows.push({
			level: 'muted',
			name: 'Wi-Fi 策略分流',
			summary: selected.length ? ('已选 ' + selected.length + ' 个 SSID（待启用）') : '未选择 Wi-Fi',
			detail: '仅选中的 Wi-Fi SSID 会走策略路由表 ' + (cfg.table_id || 210) + '；有线网口电脑和未选中的 Wi-Fi 始终直连校园网。'
		});
	} else if (!selected.length) {
		rows.push({
			level: 'warn',
			name: 'Wi-Fi 策略分流',
			summary: '隧道已就绪，尚未选择 Wi-Fi',
			detail: '建议先点“测试隧道连通性”确认通畅，再在下方列表中开启手机所连 Wi-Fi 的隧道开关。'
		});
	} else if (allMarked) {
		rows.push({
			level: 'ok',
			name: 'Wi-Fi 策略分流',
			summary: '已生效（' + selected.length + ' 个 SSID）',
			detail: '已对 ' + selected.map(function(s) { return s.ssid; }).join('、') +
				' 打标路由至 wgtunnel（表 ' + (cfg.table_id || 210) + '）；有线设备与局域网互访（192.168.1.1 / 邻传）不受影响。'
		});
	} else {
		rows.push({
			level: 'warn',
			name: 'Wi-Fi 策略分流',
			summary: '网桥规则待生效',
			detail: (rt.wifi_held && rt.killswitch_active ? '未识别且没有原隧道标记的无线接口已暂停外网转发。' : '尚未确认全部选中接口的标记。') +
				'无线启动完成后请再次检查，必要时点击“立即重新应用”。'
		});
	}

	// 3. DNS 封装与断隧防泄漏
	rows.push({
		level: cfg.killswitch && protectedWifi ? 'ok' : 'warn',
		name: 'DNS 封装与防泄漏',
		summary: !cfg.killswitch ? 'Kill-Switch 已关闭' : protectedWifi ? 'Kill-Switch 已开启' : 'Kill-Switch 待确认',
		detail: '隧道内 DNS：' + (cfg.tunnel_dns || '223.5.5.5') +
			' ｜ 已加密转发 ' + (rt.tunneled_packets || 0) + ' 包' +
			' ｜ 隧道 DNS ' + (rt.dns_dnat_packets || 0) + ' 包' +
			' ｜ 防泄漏拦截 ' + (rt.killswitch_blocked || 0) + ' 包。'
	});

	return rows;
}

return view.extend({
	parseWgConf: parseWgConf,
	formatBytes: formatBytes,
	formatHandshake: formatHandshake,
	buildServerConfigSnippet: buildServerConfigSnippet,
	buildOverviewRows: buildOverviewRows,

	load: function() {
		return L.resolveDefault(readStatus(), null);
	},

	renderOverviewBox: function(st) {
		var rows = buildOverviewRows(st);
		return E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th', 'style': 'width:20%' }, [ '运行项' ]),
				E('th', { 'class': 'th', 'style': 'width:26%' }, [ '当前状态' ]),
				E('th', { 'class': 'th' }, [ '实时详情与流量计数' ])
			])
		].concat(rows.map(function(r) {
			return E('tr', { 'class': 'tr' }, [
				E('td', { 'class': 'td' }, [ E('strong', {}, [ r.name ]) ]),
				E('td', { 'class': 'td' }, [ badge(r.level, r.summary) ]),
				E('td', { 'class': 'td' }, [ r.detail ])
			]);
		})));
	},

	renderSsidTable: function(st) {
		var self = this;
		if (!st)
			return E('p', {}, [ '无法读取状态，请确认已安装 WiFi 加密隧道模块。' ]);
		var cfg = st.config || {};
		var rt = st.runtime || {};
		var ssids = st.ssids || [];
		if (!ssids.length)
			return E('p', {}, [ '未检测到无线 Wi-Fi，请先在“网络 → 无线”中启用至少一个 AP 热点。' ]);

		return E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, [ 'WiFi 名称（SSID）' ]),
				E('th', { 'class': 'th' }, [ '当前分流策略' ]),
				E('th', { 'class': 'th' }, [ '在线设备' ]),
				E('th', { 'class': 'th' }, [ '操作' ])
			])
		].concat(ssids.map(function(s) {
			var stateBadge;
			if (rt.net_pending) {
				stateBadge = badge('warn', '等待网络配置重新应用');
			} else if (rt.fw_pending) {
				stateBadge = badge('warn', '等待防火墙重新应用');
			} else if (s.unexpected) {
				stateBadge = badge('warn', '旧分流标记尚未移除');
			} else if (s.pending) {
				stateBadge = badge('warn', '外网转发暂停，等待重新应用');
			} else if (s.lanonly && s.tunneled) {
				stateBadge = badge('warn', '仅内网（优先于隧道）');
			} else if (s.lanonly) {
				stateBadge = badge('muted', '仅内网（无法上外网）');
			} else if (s.tunneled && cfg.enabled && rt.config_ready) {
				stateBadge = s.active && rt.bridge_active
					? badge('ok', '走 WireGuard 加密隧道')
					: badge('warn', '网桥分流待确认');
			} else if (s.tunneled) {
				stateBadge = badge('warn', '已选定（等待启用隧道）');
			} else {
				stateBadge = badge('muted', s.disabled ? 'WiFi 未开启' : '直连校园网');
			}

			var btn = E('button', {
				'class': 'btn cbi-button ' + (s.tunneled ? 'cbi-button-reset' : 'cbi-button-apply'),
				'click': function(ev) { return self.toggleSsid(s.ssid, !s.tunneled, ev.currentTarget); }
			}, [ s.tunneled ? '恢复直连' : '开启走加密隧道' ]);

			return E('tr', { 'class': 'tr' }, [
				E('td', { 'class': 'td', 'data-title': 'WiFi 名称（SSID）' }, [
					E('strong', {}, [ s.ssid ]),
					s.radio ? (' (' + s.radio + ')') : ''
				]),
				E('td', { 'class': 'td', 'data-title': '当前分流策略' }, [ stateBadge ]),
				E('td', { 'class': 'td', 'data-title': '在线设备' }, [
					(s.ifnames && s.ifnames.length) ? String(s.stations || 0) : '-'
				]),
				E('td', { 'class': 'td cbi-section-actions' }, [ btn ])
			]);
		})));
	},

	toggleSsid: function(ssid, on, btn) {
		var self = this;
		btn.disabled = true;
		return fs.exec(CTL, [ 'set', ssid, on ? '1' : '0' ]).then(function(res) {
			if (res.code == 5)
				return ui.addNotification(null, E('p', {}, [ res.stderr || '部分无线接口仍待确认。' ]), 'warning');
			if (res.code != 0)
				throw new Error(res.stderr || ('退出码 ' + res.code));
			ui.addNotification(null, E('p', {}, [
				on ? ('已选中“' + ssid + '”，请在分流列表确认生效状态。')
				   : ('已为“' + ssid + '”关闭加密隧道，恢复直连校园网。')
			]), 'info');
		}).catch(function(err) {
			ui.addNotification(null, E('p', {}, [ '切换失败：' + (err.message || err) ]), 'error');
		}).then(function() {
			btn.disabled = false;
			return self.refresh();
		});
	},

	runApply: function(btn) {
		var self = this;
		btn.disabled = true;
		return fs.exec(CTL, [ 'apply' ]).then(function(res) {
			if (res.code == 2)
				return ui.addNotification(null, E('p', {}, [ res.stderr || '部分无线接口仍待确认。' ]), 'warning');
			if (res.code != 0)
				throw new Error(res.stderr || ('退出码 ' + res.code));
			ui.addNotification(null, E('p', {}, [ '已重新同步 WireGuard 接口、策略路由与防火墙规则。' ]), 'info');
		}).catch(function(err) {
			ui.addNotification(null, E('p', {}, [ '重新应用失败：' + (err.message || err) ]), 'error');
		}).then(function() {
			btn.disabled = false;
			return self.refresh();
		});
	},

	runTest: function(btn) {
		var self = this;
		btn.disabled = true;
		if (self.testResultBox)
			self.testResultBox.replaceChildren(badge('muted', '正在经 wgtunnel 探测隧道内 DNS 连通性，请稍候（约 3 秒）...'));
		return fs.exec(CTL, [ 'test' ]).then(function(res) {
			if (res.code != 0)
				throw new Error(res.stderr || ('退出码 ' + res.code));
			var data = JSON.parse(res.stdout);
			if (data.ok) {
				if (self.testResultBox) {
					self.testResultBox.replaceChildren(
						badge('ok', '隧道通畅（RTT ' + data.rtt_ms + ' ms）'),
						E('span', { 'style': 'margin-left:8px;font-size:13px' }, [
							'经 wgtunnel 访问 ' + data.target + ' 正常，握手 ' + formatHandshake(data.handshake_age, data.handshake_age >= 0 ? 1 : 0) +
							'，累计收 ' + formatBytes(data.rx_bytes) + ' / 发 ' + formatBytes(data.tx_bytes) + '。可以放心开启下方 Wi-Fi 隧道开关。'
						])
					);
				}
			} else {
				if (self.testResultBox) {
					self.testResultBox.replaceChildren(
						badge('error', '隧道探测未通'),
						E('span', { 'style': 'margin-left:8px;font-size:13px' }, [ data.error || '请检查配置与服务端状态' ])
					);
				}
			}
		}).catch(function(err) {
			if (self.testResultBox) {
				self.testResultBox.replaceChildren(
					badge('error', '测试执行异常'),
					E('span', { 'style': 'margin-left:8px;font-size:13px' }, [ err.message || String(err) ])
				);
			}
		}).then(function() {
			btn.disabled = false;
			return self.refresh();
		});
	},

	runGenKey: function(btn) {
		var self = this;
		var rt = (self.lastStatus && self.lastStatus.runtime) || {};
		if (rt.net_pending || rt.fw_pending) {
			ui.addNotification(null, E('p', {}, [ '配置尚未生效，请先重新应用，再生成密钥。' ]), 'warning');
			return;
		}
		if (self.lastStatus && self.lastStatus.config && self.lastStatus.config.enabled &&
		    !window.confirm('新密钥会立即替换正在使用的密钥。服务端更新本机公钥前，隧道将中断。是否继续？'))
			return;
		if (self.testResultBox) self.testResultBox.replaceChildren();
		btn.disabled = true;
		return fs.exec(CTL, [ 'genkey' ]).then(function(res) {
			if (res.code != 0)
				throw new Error(res.stderr || ('退出码 ' + res.code));
			var data = JSON.parse(res.stdout);
			if (self.pubKeyInput)
				self.pubKeyInput.value = data.public_key || '';
			if (self.formInputs && self.formInputs.private_key) {
				self.formInputs.private_key.value = '';
				self.formInputs.private_key.placeholder = '已生成并安全保存新私钥（留空表示保持当前私钥）';
			}
			ui.addNotification(null, E('p', {}, [ '已生成新的路由器 WireGuard 密钥对，请把下方“本机公钥”复制到你的 VPS 服务端配置中。' ]), 'info');
			return self.refresh(true);
		}).catch(function(err) {
			ui.addNotification(null, E('p', {}, [ '生成密钥失败：' + (err.message || err) ]), 'error');
		}).then(function() {
			btn.disabled = false;
		});
	},

	importWgConf: function() {
		var text = this.importTextarea ? this.importTextarea.value : '';
		if (!text.trim()) {
			ui.addNotification(null, E('p', {}, [ '请先粘贴 WireGuard 客户端配置（wg0.conf）内容。' ]), 'warning');
			return;
		}
		var parsed = parseWgConf(text);
		if (parsed.error) {
			ui.addNotification(null, E('p', {}, [ parsed.error ]), 'error');
			return;
		}
		var keys = Object.keys(parsed.fields);
		if (!keys.length) {
			ui.addNotification(null, E('p', {}, [ '未识别到有效的 [Interface] / [Peer] 字段，请检查配置格式。' ]), 'error');
			return;
		}
		var inp = this.formInputs || {};
		keys.forEach(function(k) {
			if (inp[k]) inp[k].value = parsed.fields[k];
		});
		// 完整 Peer 替换旧 Peer。手动编辑时留空仍表示保留已保存的 PSK。
		if (parsed.fields.peer_public_key) {
			var clearPsk = !parsed.fields.preshared_key;
			if (clearPsk && inp.preshared_key) inp.preshared_key.value = '';
			if (inp.clear_preshared_key) inp.clear_preshared_key.checked = clearPsk;
			if (clearPsk) parsed.warnings.push('新 Peer 没有预共享密钥，保存时将清除旧密钥');
		}
		var msg = '已解析并填入 ' + keys.length + ' 项参数，请确认无误后点击“保存并应用”。';
		if (parsed.warnings.length)
			msg += ' 注意：' + parsed.warnings.join('；');
		ui.addNotification(null, E('p', {}, [ msg ]), 'info');
	},

	saveConfig: function(btn) {
		var self = this;
		var inp = this.formInputs || {};
		var args = [ 'configure' ];
		args.push('enabled=' + (inp.enabled.checked ? '1' : '0'));
		args.push('killswitch=' + (inp.killswitch.checked ? '1' : '0'));
		if (inp.private_key.value.trim())
			args.push('private_key=' + inp.private_key.value.trim());
		args.push('address=' + inp.address.value.trim());
		args.push('peer_public_key=' + inp.peer_public_key.value.trim());
		if (inp.clear_preshared_key && inp.clear_preshared_key.checked) {
			args.push('clear_preshared_key=1');
		} else if (inp.preshared_key.value.trim()) {
			args.push('preshared_key=' + inp.preshared_key.value.trim());
		}
		args.push('endpoint_host=' + inp.endpoint_host.value.trim());
		args.push('endpoint_port=' + inp.endpoint_port.value.trim());
		args.push('tunnel_dns=' + inp.tunnel_dns.value.trim());
		args.push('mtu=' + inp.mtu.value.trim());
		args.push('keepalive=' + inp.keepalive.value.trim());
		args.push('table_id=' + inp.table_id.value.trim());

		if (self.testResultBox) self.testResultBox.replaceChildren();
		btn.disabled = true;
		return fs.exec(CTL, args).then(function(res) {
			if (res.code != 0 && res.code != 5)
				throw new Error(res.stderr || ('退出码 ' + res.code));
			inp.private_key.value = '';
			inp.preshared_key.value = '';
			if (self.importTextarea) self.importTextarea.value = '';
			if (inp.clear_preshared_key) inp.clear_preshared_key.checked = false;
			if (res.code == 5)
				ui.addNotification(null, E('p', {}, [ res.stderr || '配置已保存，部分无线接口仍待确认。' ]), 'warning');
			else
				ui.addNotification(null, E('p', {}, [ '配置已保存并应用。建议点“测试隧道连通性”确认握手正常后再开启 Wi-Fi 隧道。' ]), 'info');
			return self.refresh(true);
		}).catch(function(err) {
			ui.addNotification(null, E('p', {}, [ '保存或应用失败：' + (err.message || err) ]), 'error');
			return self.refresh();
		}).then(function() {
			btn.disabled = false;
		});
	},

	syncServerGuide: function(st) {
		var cfg = (st && st.config) || {};
		if (this.pubKeyInput)
			this.pubKeyInput.value = cfg.public_key || '（尚未生成或填写本机私钥）';
		if (this.serverGuidePre)
			this.serverGuidePre.textContent = buildServerConfigSnippet(cfg);
		if (this.formInputs && this.formInputs.private_key) {
			this.formInputs.private_key.placeholder = cfg.has_private_key
				? '已安全保存本机私钥（留空表示保持不变）'
				: '必填：点上方“生成新密钥对”或手动粘贴 44 位私钥';
		}
		if (this.formInputs && this.formInputs.preshared_key) {
			this.formInputs.preshared_key.placeholder = cfg.has_preshared_key
				? '已保存预共享密钥（留空不变，或勾选下方清除）'
				: '可选：与服务端一致的 44 位 PresharedKey';
		}
	},

	refresh: function(syncGuide) {
		var self = this;
		return L.resolveDefault(readStatus(), null).then(function(st) {
			if (!st) return;
			self.lastStatus = st;
			if (self.testResultBox && st.runtime && (st.runtime.net_pending || st.runtime.fw_pending))
				self.testResultBox.replaceChildren(badge('warn', '配置尚未生效，请重新应用后再测试。'));
			if (self.overviewBox)
				self.overviewBox.replaceChildren(self.renderOverviewBox(st));
			if (self.ssidBox)
				self.ssidBox.replaceChildren(self.renderSsidTable(st));
			if (syncGuide)
				self.syncServerGuide(st);
		});
	},

	makeFieldRow: function(label, desc, control) {
		return E('div', { 'class': 'cbi-value' }, [
			E('label', { 'class': 'cbi-value-title' }, [ label ]),
			E('div', { 'class': 'cbi-value-field' }, [
				control,
				desc ? E('div', { 'class': 'cbi-value-description' }, [ desc ]) : ''
			])
		]);
	},

	render: function(st) {
		var self = this;
		var cfg = (st && st.config) || {};
		this.lastStatus = st;
		this.overviewBox = E('div', {}, [ this.renderOverviewBox(st) ]);
		this.ssidBox = E('div', {}, [ this.renderSsidTable(st) ]);
		this.testResultBox = E('div', { 'style': 'margin-top:10px;min-height:24px' }, []);

		// 快捷操作栏
		var actionBar = E('div', { 'style': 'display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px' }, [
			E('button', {
				'class': 'btn cbi-button cbi-button-action',
				'click': function(ev) { return self.runTest(ev.currentTarget); }
			}, [ '测试隧道连通性' ]),
			E('button', {
				'class': 'btn cbi-button cbi-button-apply',
				'click': function(ev) { return self.runApply(ev.currentTarget); }
			}, [ '立即重新应用' ]),
			E('button', {
				'class': 'btn cbi-button',
				'click': function() { return self.refresh(true); }
			}, [ '刷新状态' ])
		]);

		// 表单输入控件（不随 10s 轮询重建，避免打断用户输入）
		this.pubKeyInput = E('input', {
			'type': 'text',
			'class': 'cbi-input-text',
			'readonly': 'readonly',
			'style': 'font-family:monospace;max-width:440px',
			'value': cfg.public_key || '（尚未生成或填写本机私钥）'
		});

		this.importTextarea = E('textarea', {
			'rows': 5,
			'style': 'width:100%;max-width:680px;font-family:monospace;font-size:12px',
			'placeholder': '[Interface]\nPrivateKey = ...\nAddress = 10.66.66.2/32\nDNS = 223.5.5.5\n\n[Peer]\nPublicKey = ...\nEndpoint = 1.2.3.4:51820\nAllowedIPs = 0.0.0.0/0\nPersistentKeepalive = 25'
		});

		this.formInputs = {
			enabled: E('input', { 'type': 'checkbox', 'checked': cfg.enabled ? 'checked' : null }),
			killswitch: E('input', { 'type': 'checkbox', 'checked': (cfg.killswitch !== false) ? 'checked' : null }),
			private_key: E('input', {
				'type': 'password',
				'class': 'cbi-input-text',
				'autocomplete': 'off',
				'style': 'font-family:monospace;max-width:440px',
				'placeholder': cfg.has_private_key ? '已安全保存本机私钥（留空表示保持不变）' : '必填：点上方“生成新密钥对”或手动粘贴 44 位私钥'
			}),
			address: E('input', {
				'type': 'text',
				'class': 'cbi-input-text',
				'style': 'font-family:monospace;max-width:260px',
				'value': cfg.address || '10.66.66.2/32'
			}),
			peer_public_key: E('input', {
				'type': 'text',
				'class': 'cbi-input-text',
				'style': 'font-family:monospace;max-width:440px',
				'value': cfg.peer_public_key || '',
				'placeholder': '服务端 44 位 WireGuard 公钥'
			}),
			preshared_key: E('input', {
				'type': 'password',
				'input': function(ev) {
					if (ev.currentTarget.value.trim()) self.formInputs.clear_preshared_key.checked = false;
				},
				'class': 'cbi-input-text',
				'autocomplete': 'off',
				'style': 'font-family:monospace;max-width:440px',
				'placeholder': cfg.has_preshared_key ? '已保存预共享密钥（留空不变，或勾选下方清除）' : '可选：与服务端一致的 44 位 PresharedKey'
			}),
			clear_preshared_key: E('input', { 'type': 'checkbox' }),
			endpoint_host: E('input', {
				'type': 'text',
				'class': 'cbi-input-text',
				'style': 'max-width:300px',
				'value': cfg.endpoint_host || '',
				'placeholder': '国内 VPS 公网 IP 或 DDNS 域名'
			}),
			endpoint_port: E('input', {
				'type': 'number',
				'class': 'cbi-input-text',
				'min': '1',
				'max': '65535',
				'style': 'max-width:140px',
				'value': String(cfg.endpoint_port || 51820)
			}),
			tunnel_dns: E('input', {
				'type': 'text',
				'class': 'cbi-input-text',
				'style': 'font-family:monospace;max-width:220px',
				'value': cfg.tunnel_dns || '223.5.5.5'
			}),
			mtu: E('input', {
				'type': 'number',
				'class': 'cbi-input-text',
				'min': '1280',
				'max': '1500',
				'style': 'max-width:140px',
				'value': String(cfg.mtu || 1380)
			}),
			keepalive: E('input', {
				'type': 'number',
				'class': 'cbi-input-text',
				'min': '0',
				'max': '600',
				'style': 'max-width:140px',
				'value': String(cfg.keepalive != null ? cfg.keepalive : 25)
			}),
			table_id: E('input', {
				'type': 'number',
				'class': 'cbi-input-text',
				'min': '100',
				'max': '250',
				'style': 'max-width:140px',
				'value': String(cfg.table_id || 210)
			})
		};

		var keyTools = E('div', { 'style': 'display:flex;flex-wrap:wrap;gap:8px;align-items:center' }, [
			this.pubKeyInput,
			E('button', {
				'class': 'btn cbi-button cbi-button-action',
				'click': function(ev) { return self.runGenKey(ev.currentTarget); }
			}, [ '生成新密钥对' ]),
			E('button', {
				'class': 'btn cbi-button',
				'click': function() {
					var val = self.pubKeyInput.value;
					if (!val || val.indexOf('（') === 0) return;
					copyText(val).then(function(ok) {
						ui.addNotification(null, E('p', {}, [ ok ? '已复制本机公钥。' : '请手动选中上方公钥复制。' ]), 'info');
					});
				}
			}, [ '复制公钥' ])
		]);

		var pskWrap = E('div', {}, [
			this.formInputs.preshared_key,
			E('label', { 'style': 'display:inline-flex;align-items:center;gap:6px;margin-left:10px;font-size:12px' }, [
				this.formInputs.clear_preshared_key,
				'清除已保存的预共享密钥'
			])
		]);

		this.serverGuidePre = E('pre', {
			'style': 'background:#f8f9fa;border:1px solid #dadce0;border-radius:6px;padding:12px;overflow-x:auto;font-size:12px;line-height:1.5;white-space:pre'
		}, [ buildServerConfigSnippet(cfg) ]);

		poll.add(L.bind(this.refresh, this, false), 10);

		return E([], [
			E('h2', { 'name': 'content' }, [ 'WiFi 加密隧道（WireGuard）' ]),
			E('div', { 'class': 'cbi-map-descr' }, [
				'仅将选中的 Wi-Fi SSID 外网流量与 DNS 透明封装进 WireGuard 加密隧道（推荐对接国内轻量云或家里宽带），从物理上把手机、平板特征完全封装成单一加密 UDP 流；有线网口电脑继续直连校园网不占服务器流量，且局域网互访（192.168.1.1、邻传、同网段投屏）照常可用。'
			]),

			// 1. 状态总览与快速测试
			E('div', { 'class': 'cbi-section' }, [
				E('h3', {}, [ '运行状态与实时计数' ]),
				actionBar,
				this.overviewBox,
				this.testResultBox
			]),

			// 2. 按 SSID 开关
			E('div', { 'class': 'cbi-section' }, [
				E('h3', {}, [ '按 Wi-Fi 名称（SSID）分流' ]),
				E('div', { 'class': 'cbi-section-descr' }, [
					'推荐先在下方填好服务端并点“测试隧道连通性”确认通畅，再开启手机所连 Wi-Fi 的开关。按 SSID 名称生效，2.4G / 5G 同名会一起走隧道。'
				]),
				this.ssidBox
			]),

			// 3. WireGuard 隧道参数
			E('div', { 'class': 'cbi-section' }, [
				E('h3', {}, [ 'WireGuard 隧道配置' ]),
				E('details', { 'style': 'margin-bottom:14px;padding:10px 12px;background:#f8f9fa;border:1px solid #e0e0e0;border-radius:6px' }, [
					E('summary', { 'style': 'cursor:pointer;font-weight:600' }, [ '快捷导入：粘贴现成的 wg0.conf 客户端配置' ]),
					E('div', { 'style': 'margin-top:8px' }, [
						this.importTextarea,
						E('div', { 'style': 'margin-top:8px' }, [
							E('button', {
								'class': 'btn cbi-button cbi-button-action',
								'click': L.bind(this.importWgConf, this)
							}, [ '解析并填入下方表单' ])
						])
					])
				]),

				this.makeFieldRow('启用加密隧道', '开启后创建 wgtunnel 接口与独立策略路由表，仅对上方选中的 Wi-Fi 生效。', E('label', { 'style': 'display:inline-flex;align-items:center;gap:6px' }, [ this.formInputs.enabled, '启用 WiFi WireGuard 隧道' ])),
				this.makeFieldRow('断隧防泄漏（Kill-Switch）', '强烈建议开启：当隧道断开或尚未握手时，直接阻断选中 Wi-Fi 出校园网，绝不回退裸奔泄漏手机指纹。', E('label', { 'style': 'display:inline-flex;align-items:center;gap:6px' }, [ this.formInputs.killswitch, '阻止选中 Wi-Fi 回退校园网直连（推荐）' ])),
				this.makeFieldRow('本机公钥（填到服务端）', '由路由器私钥派生；点“生成新密钥对”可一键生成并安全保存私钥到 /etc/config/wifi-wgtunnel（权限 0600）。', keyTools),
				this.makeFieldRow('本机私钥（PrivateKey）', '出于安全，页面不回显已保存私钥；若已点击“生成新密钥对”，此处留空即可。', this.formInputs.private_key),
				this.makeFieldRow('隧道内 IP（Address）', '客户端虚拟地址，需与服务端 AllowedIPs 一致（默认 10.66.66.2/32）。', this.formInputs.address),
				this.makeFieldRow('服务端公钥（Peer PublicKey）', '国内 VPS / 服务端 wg0 的公钥。', this.formInputs.peer_public_key),
				this.makeFieldRow('服务端地址（Endpoint Host）', '国内 VPS 公网 IPv4 或 DDNS 域名；WAN 重连后会自动刷新域名解析。', this.formInputs.endpoint_host),
				this.makeFieldRow('服务端端口（Endpoint Port）', '默认 51820；若校园网限速/拦截 51820，可改为 UDP 443 / 1194 / 4500 等端口。', this.formInputs.endpoint_port),
				this.makeFieldRow('隧道内 DNS（IPv4）', '选中 Wi-Fi 的全部 53 端口 DNS 查询会直接 DNAT 至此地址并走隧道，绝不经过校园网 DNS（推荐 223.5.5.5 或 119.29.29.29）。', this.formInputs.tunnel_dns),
				this.makeFieldRow('预共享密钥（可选）', '如服务端配置了 PresharedKey 可在此填写，否则留空。', pskWrap),
				this.makeFieldRow('MTU / 心跳 / 路由表', 'MTU 默认 1380（适配校园网及隧道封装防分片）；心跳默认 25 秒保活 NAT；路由表默认 210。', E('div', { 'style': 'display:flex;flex-wrap:wrap;gap:10px;align-items:center' }, [
					E('span', {}, [ 'MTU ' ]), this.formInputs.mtu,
					E('span', {}, [ '心跳(秒) ' ]), this.formInputs.keepalive,
					E('span', {}, [ '路由表 ' ]), this.formInputs.table_id
				])),
				E('div', { 'style': 'margin-top:14px' }, [
					E('button', {
						'class': 'btn cbi-button cbi-button-save',
						'click': function(ev) { return self.saveConfig(ev.currentTarget); }
					}, [ '保存并应用' ])
				])
			]),

			// 4. 服务端配置参考模板
			E('div', { 'class': 'cbi-section' }, [
				E('details', {}, [
					E('summary', { 'style': 'cursor:pointer;font-weight:600;font-size:15px' }, [ '国内 VPS 服务端 3 分钟部署模板（已自动填入本机公钥）' ]),
					E('div', { 'style': 'margin-top:10px' }, [
						E('p', { 'class': 'cbi-section-descr' }, [
							'在任意国内轻量云（Ubuntu/Debian，2~5 Mbps 即可满足手机刷视频/日常上网）安装 wireguard（apt update && apt install -y wireguard iptables），在云服务器安全组放行对应 UDP 端口，将以下内容写入 /etc/wireguard/wg0.conf 后执行 wg-quick up wg0 && systemctl enable wg-quick@wg0：'
						]),
						this.serverGuidePre,
						E('button', {
							'class': 'btn cbi-button',
							'style': 'margin-top:8px',
							'click': function() {
								var txt = self.serverGuidePre ? self.serverGuidePre.textContent : '';
								copyText(txt).then(function(ok) {
									ui.addNotification(null, E('p', {}, [ ok ? '已复制服务端 wg0.conf 模板。' : '请手动选中上方配置复制。' ]), 'info');
								});
							}
						}, [ '复制服务端配置模板' ])
					])
				])
			])
		]);
	},

	handleSave: null,
	handleSaveApply: null,
	handleReset: null
});
