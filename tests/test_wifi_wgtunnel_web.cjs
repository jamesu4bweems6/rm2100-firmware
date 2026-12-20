const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(
	path.join(__dirname, '../files/www/luci-static/resources/view/wifi-wgtunnel-v1.js'),
	'utf8'
);

const notices = [];
const page = new Function('view', 'E', 'ui', source)(
	{ extend: obj => obj },
	(tag, attrs, children) => ({ tag, attrs: attrs || {}, children: children || [] }),
	{ addNotification: (_, body, type) => notices.push({ text: flattenText(body), type }) }
);

function flattenText(node) {
	if (node == null) return '';
	if (Array.isArray(node)) return node.map(flattenText).join(' ');
	if (typeof node === 'object') return flattenText(node.children);
	return String(node);
}

function findSpans(node, out = []) {
	if (!node || typeof node !== 'object') return out;
	if (Array.isArray(node)) {
		node.forEach(item => findSpans(item, out));
		return out;
	}
	if (node.tag === 'span') out.push({ style: node.attrs.style || '', text: flattenText(node) });
	findSpans(node.children, out);
	return out;
}

// 1. wg0.conf 解析：双栈 Address、多 DNS、注释、PresharedKey、Endpoint 域名与端口
const sampleConf = `
# client config
[Interface]
PrivateKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA= # inline comment
Address = 10.77.0.2/32, fd42:42:42::2/128
DNS = 223.5.5.5, 119.29.29.29
MTU = 1360

[Peer]
PublicKey = CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC=
PresharedKey = DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD=
Endpoint = wg.example.cn:443
AllowedIPs = 0.0.0.0/0, ::/0
PersistentKeepalive = 20
`;
const parsed = page.parseWgConf(sampleConf);
assert.equal(parsed.warnings.length, 0);
assert.equal(parsed.fields.private_key, 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=');
assert.equal(parsed.fields.address, '10.77.0.2/32');
assert.equal(parsed.fields.tunnel_dns, '223.5.5.5');
assert.equal(parsed.fields.mtu, '1360');
assert.equal(parsed.fields.peer_public_key, 'CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC=');
assert.equal(parsed.fields.preshared_key, 'DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD=');
assert.equal(parsed.fields.endpoint_host, 'wg.example.cn');
assert.equal(parsed.fields.endpoint_port, '443');
assert.equal(parsed.fields.keepalive, '20');

// IPv6 Endpoint 应给出告警且不崩溃
const v6Parsed = page.parseWgConf('[Peer]\nEndpoint = [2001:db8::1]:51820\n');
assert.ok(v6Parsed.warnings.some(w => /IPv6/.test(w)));

// 多 Peer 输入必须整份拒绝，避免公钥、PSK 和 Endpoint 被拼到不同的 Peer 上。
const multiConf = sampleConf + '\n[ pEeR ] # second peer\nPublicKey = other\nEndpoint = two.example:1194\n';
const multi = page.parseWgConf(multiConf);
assert.match(multi.error, /多个 \[Peer\]/);
assert.deepEqual(multi.fields, {});
const originalForm = {
	private_key: { value: 'old private' }, peer_public_key: { value: 'old public' },
	preshared_key: { value: 'old psk' }, clear_preshared_key: { checked: true },
	endpoint_host: { value: 'old.example' }, endpoint_port: { value: '8888' }
};
const formInputs = JSON.parse(JSON.stringify(originalForm));
page.importWgConf.call({ importTextarea: { value: multiConf }, formInputs });
assert.deepEqual(formInputs, originalForm);
assert.equal(notices[0].type, 'error');
assert.match(notices[0].text, /多个 \[Peer\]/);
page.importWgConf.call({ importTextarea: { value: '[Peer]\nEndpoint=two.example:443' }, formInputs });
assert.deepEqual(formInputs, originalForm);
assert.match(notices.at(-1).text, /PublicKey/);

const importState = { importTextarea: { value: sampleConf }, formInputs };
page.importWgConf.call(importState);
assert.equal(formInputs.preshared_key.value, parsed.fields.preshared_key);
assert.equal(formInputs.clear_preshared_key.checked, false);
const withoutPsk = '[Peer]\nPublicKey = two\nEndpoint = two.example:8443';
importState.importTextarea.value = withoutPsk;
page.importWgConf.call(importState);
assert.equal(formInputs.peer_public_key.value, 'two');
assert.equal(formInputs.preshared_key.value, '');
assert.equal(formInputs.clear_preshared_key.checked, true);
assert.match(notices.at(-1).text, /清除旧密钥/);
importState.importTextarea.value = sampleConf;
page.importWgConf.call(importState);
assert.equal(formInputs.clear_preshared_key.checked, false);
importState.importTextarea.value = '[Interface]\nMTU = 1380';
page.importWgConf.call(importState);
assert.equal(formInputs.preshared_key.value, parsed.fields.preshared_key);
assert.equal(formInputs.clear_preshared_key.checked, false);

// 2. 流量与握手时间格式化
assert.equal(page.formatBytes(512), '512 B');
assert.equal(page.formatBytes(2048), '2.0 KB');
assert.equal(page.formatBytes(5 * 1024 * 1024), '5.00 MB');
assert.equal(page.formatHandshake(-1, 0), '尚未握手');
assert.equal(page.formatHandshake(25, 1700000000), '25 秒前');
assert.equal(page.formatHandshake(125, 1700000000), '2 分钟前');

// 3. 服务端 wg0.conf 模板自动填入路由器公钥与子网
const snippet = page.buildServerConfigSnippet({
	public_key: 'BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=',
	address: '10.88.9.2/32',
	endpoint_port: 443,
	has_preshared_key: true
});
assert.match(snippet, /Address = 10\.88\.9\.1\/24/);
assert.match(snippet, /ListenPort = 443/);
assert.match(snippet, /PublicKey = BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=/);
assert.match(snippet, /AllowedIPs = 10\.88\.9\.2\/32/);
assert.match(snippet, /PresharedKey =/);

// 4. 状态总览：已握手正常（绿色） vs 握手超时（黄色） vs 未启用（灰色）
const connectedTree = page.renderOverviewBox({
	config: { enabled: true, killswitch: true, endpoint_host: '1.2.3.4', endpoint_port: 51820, tunnel_dns: '223.5.5.5', table_id: 210 },
	runtime: {
		wg_installed: true, config_ready: true, iface_up: true, bridge_active: true, killswitch_active: true,
		endpoint: '1.2.3.4:51820', latest_handshake: 1700000000, handshake_age: 18,
		rx_bytes: 204800, tx_bytes: 102400, dns_dnat_packets: 15, tunneled_packets: 320, killswitch_blocked: 2
	},
	ssids: [{ ssid: 'PhoneWiFi', tunneled: true, active: true, lanonly: false, ifnames: ['phy1-ap0'], stations: 2 }]
});
const connectedText = flattenText(connectedTree);
assert.match(connectedText, /已握手连接/);
assert.match(connectedText, /已生效（1 个 SSID）/);
assert.match(connectedText, /Kill-Switch 已开启/);
assert.match(connectedText, /已加密转发 320 包/);
const connectedBadges = findSpans(connectedTree);
assert.ok(connectedBadges.every(b => /#e6f4ea/.test(b.style)), 'all badges should be green when healthy');

const staleTree = page.renderOverviewBox({
	config: { enabled: true, killswitch: false, endpoint_host: '1.2.3.4', endpoint_port: 51820, tunnel_dns: '223.5.5.5', table_id: 210 },
	runtime: { wg_installed: true, config_ready: true, iface_up: true, bridge_active: false, latest_handshake: 1700000000, handshake_age: 300 },
	ssids: []
});
assert.match(flattenText(staleTree), /握手已过期/);
assert.match(flattenText(staleTree), /Kill-Switch 已关闭/);

// 5. SSID 列表：包含“仅内网与隧道冲突”提示
const ssidTree = page.renderSsidTable({
	config: { enabled: true },
	runtime: { config_ready: true, bridge_active: true },
	ssids: [
		{ ssid: 'PhoneWiFi', radio: 'radio1', disabled: false, tunneled: true, active: true, lanonly: false, ifnames: ['phy1-ap0'], stations: 2 },
		{ ssid: 'ConflictWiFi', radio: 'radio0', disabled: false, tunneled: true, lanonly: true, ifnames: ['phy0-ap0'], stations: 1 },
		{ ssid: 'DirectWiFi', radio: 'radio1', disabled: false, tunneled: false, lanonly: false, ifnames: ['phy1-ap1'], stations: 0 }
	]
});
const ssidText = flattenText(ssidTree);
assert.match(ssidText, /走 WireGuard 加密隧道/);
assert.match(ssidText, /仅内网（优先于隧道）/);
assert.match(ssidText, /直连校园网/);

// 网桥表存在不代表所有 SSID 都有标记，重载失败时也不能显示成功。
const partial = {
	config: { enabled: true, killswitch: true },
	runtime: { config_ready: true, bridge_active: true, killswitch_active: true },
	ssids: [
		{ ssid: 'A', tunneled: true, active: true, ifnames: ['phy1-ap0'] },
		{ ssid: 'B', tunneled: true, active: false, ifnames: ['phy1-ap1'] }
	]
};
assert.match(flattenText(page.renderOverviewBox(partial)), /网桥规则待生效/);
assert.match(flattenText(page.renderOverviewBox(partial)), /Kill-Switch 待确认/);
assert.match(flattenText(page.renderSsidTable(partial)), /网桥分流待确认/);
partial.ssids[1].active = true;
partial.runtime.wifi_pending = true;
partial.runtime.wifi_held = true;
partial.ssids[1].pending = true;
assert.match(flattenText(page.renderSsidTable(partial)), /外网转发暂停/);
assert.match(flattenText(page.renderOverviewBox(partial)), /暂停外网转发/);
assert.match(flattenText(page.renderOverviewBox(partial)), /网桥规则待生效/);
partial.ssids[1].pending = false;
partial.runtime.wifi_held = false;
partial.runtime.wifi_pending = false;
partial.runtime.killswitch_active = false;
assert.doesNotMatch(flattenText(page.renderOverviewBox(partial)), /Kill-Switch 已开启/);
partial.runtime.fw_pending = true;
assert.match(flattenText(page.renderOverviewBox(partial)), /防火墙重载待重试/);
assert.doesNotMatch(flattenText(page.renderSsidTable(partial)), /走 WireGuard 加密隧道/);
Object.assign(partial.runtime, {
	fw_pending: false, net_pending: true, iface_up: true, wg_installed: true,
	latest_handshake: 1700000000, handshake_age: 7, killswitch_active: true
});
assert.ok(page.buildOverviewRows(partial).every(row => row.level !== 'ok'));
assert.match(flattenText(page.renderSsidTable(partial)), /等待网络配置/);
partial.runtime.net_pending = false;
partial.ssids[1] = { ssid: 'B', tunneled: false, unexpected: true, ifnames: ['phy1-ap1'] };
assert.match(flattenText(page.renderSsidTable(partial)), /旧分流标记尚未移除/);
assert.doesNotMatch(flattenText(page.renderOverviewBox(partial)), /已生效/);

async function testActions() {
	const calls = [], notices = [];
	let saved;
	const actions = new Function('view', 'E', 'ui', 'fs', 'window', source)(
		{ extend: obj => obj },
		(tag, attrs, children) => ({ tag, attrs, children }),
		{ addNotification: (_, body, type) => notices.push([type, flattenText(body)]) },
		{ exec: async (_, args) => {
			calls.push(args[0]);
			if (args[0] === 'configure') saved = args;
			return { code: args[0] === 'apply' ? 2 : 5, stderr: '无线接口待确认' };
		} },
		{ confirm: () => false }
	);
	actions.refresh = () => Promise.resolve();
	actions.lastStatus = { config: { enabled: true } };
	const btn = { disabled: false };
	await actions.runGenKey(btn);
	assert.deepEqual(calls, [], '取消换钥时不能执行 genkey');
	await actions.toggleSsid('A', true, btn);
	await actions.runApply(btn);
	assert.deepEqual(calls, ['set', 'apply']);
	assert.deepEqual(notices, [['warning', '无线接口待确认'], ['warning', '无线接口待确认']]);
	assert.equal(btn.disabled, false);
	actions.lastStatus = { config: { enabled: false }, runtime: { net_pending: true } };
	await actions.runGenKey(btn);
	assert.deepEqual(calls, ['set', 'apply']);
	actions.formInputs = { ...formInputs, enabled: { checked: true }, killswitch: { checked: true } };
	for (const key of ['address', 'tunnel_dns', 'mtu', 'keepalive', 'table_id'])
		actions.formInputs[key] = { value: '' };
	actions.importTextarea = { value: withoutPsk };
	actions.importWgConf();
	await actions.saveConfig(btn);
	assert.ok(saved.includes('clear_preshared_key=1'));
	assert.ok(!saved.some(field => field.startsWith('preshared_key=')));
	actions.importTextarea.value = sampleConf;
	actions.importWgConf();
	await actions.saveConfig(btn);
	assert.ok(!saved.includes('clear_preshared_key=1'));
	assert.ok(saved.includes('preshared_key=' + parsed.fields.preshared_key));
	let refreshed = false, cleared = false;
	actions.refresh = () => { refreshed = true; };
	actions.testResultBox = { replaceChildren: () => { cleared = true; } };
	actions.formInputs.table_id.value = '210';
	const failView = new Function('view', 'E', 'ui', 'fs', source)(
		{ extend: obj => obj }, (tag, attrs, children) => ({ tag, attrs, children }),
		{ addNotification() {} }, { exec: async () => ({ code: 3, stderr: 'ifup failed' }) }
	);
	await failView.saveConfig.call(actions, btn);
	assert.ok(refreshed && cleared && !btn.disabled, '失败后应刷新状态并清除旧连通性结果');
}

testActions().then(() => console.log('wifi-wgtunnel web tests ok')).catch(error => {
	console.error(error);
	process.exitCode = 1;
});
