const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(
	path.join(__dirname, '../files/www/luci-static/resources/view/wifi-wgtunnel-v1.js'),
	'utf8'
);

const page = new Function('view', 'E', source)(
	{ extend: obj => obj },
	(tag, attrs, children) => ({ tag, attrs: attrs || {}, children: children || [] })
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
		wg_installed: true, config_ready: true, iface_up: true, bridge_active: true,
		endpoint: '1.2.3.4:51820', latest_handshake: 1700000000, handshake_age: 18,
		rx_bytes: 204800, tx_bytes: 102400, dns_dnat_packets: 15, tunneled_packets: 320, killswitch_blocked: 2
	},
	ssids: [{ ssid: 'PhoneWiFi', tunneled: true, lanonly: false, ifnames: ['phy1-ap0'], stations: 2 }]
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
	runtime: { config_ready: true },
	ssids: [
		{ ssid: 'PhoneWiFi', radio: 'radio1', disabled: false, tunneled: true, lanonly: false, ifnames: ['phy1-ap0'], stations: 2 },
		{ ssid: 'ConflictWiFi', radio: 'radio0', disabled: false, tunneled: true, lanonly: true, ifnames: ['phy0-ap0'], stations: 1 },
		{ ssid: 'DirectWiFi', radio: 'radio1', disabled: false, tunneled: false, lanonly: false, ifnames: ['phy1-ap1'], stations: 0 }
	]
});
const ssidText = flattenText(ssidTree);
assert.match(ssidText, /走 WireGuard 加密隧道/);
assert.match(ssidText, /仅内网（优先于隧道）/);
assert.match(ssidText, /直连校园网/);

console.log('wifi-wgtunnel web tests ok');
