const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../files/www/luci-static/resources/view/campus-antidetect-v1.js'), 'utf8');
const page = new Function('view', 'E', source)({ extend: obj => obj }, (tag, attrs, children) => children);
function render(runtime, redirect = false) {
    const rows = page.renderDiagnosticsBox({
        config: { enabled: true, ua_rewrite: true, upstream_doh: true, ttl_mode: '0', ipid_mode: 'off' },
        runtime: { doh_installed: true, uaproxy_installed: true, ...runtime },
        counters: { uaproxy_redirect: { loaded: redirect } },
        portal: { state: 'cooldown' }
    });
    return rows.flat(Infinity).join(' ');
}
const pending = render({ fw_reload_pending: true, dnsmasq_noresolv: true, doh_running: true }, true);
assert.match(pending, /重载未成功/);
assert.match(pending, /重定向仍在/);
assert.match(pending, /DNS 上游未确认可用/);
assert.doesNotMatch(pending, /已加密转发|已安全回退|核心链未加载/);
assert.match(pending, /认证冷却/);
assert.match(render({ dns_reload_pending: true }), /DNS 上游未确认可用/);
assert.match(render({ doh_running: true, doh_healthy: true, dnsmasq_noresolv: true }), /已加密转发/);
assert.match(render({ doh_running: true, doh_healthy: false, dnsmasq_noresolv: false }), /使用普通 DNS/);
