const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../files/www/luci-static/resources/view/campus-antidetect-v4.js'), 'utf8');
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
function renderTree(runtime, redirect = false, portal = { state: 'cooldown' }, now) {
    return page.renderDiagnosticsBox({
        config: { enabled: true, ua_rewrite: true, upstream_doh: true, ttl_mode: '0', ipid_mode: 'off' },
        runtime: { doh_installed: true, uaproxy_installed: true, ...runtime },
        counters: { uaproxy_redirect: { loaded: redirect } },
        portal, now
    });
}
function render(runtime, redirect = false, portal = { state: 'cooldown' }) {
    return flattenText(renderTree(runtime, redirect, portal));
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

function portalBadge(portal, now) {
    const spans = findSpans(renderTree({}, false, portal, now));
    return spans[spans.length - 1];
}
const badReply = portalBadge({ state: 'bad_reply' });
assert.match(badReply.text, /认证响应无效/);
assert.match(badReply.style, /#fce8e6/);
assert.doesNotMatch(badReply.style, /#e6f4ea/);
const online = portalBadge({ state: 'online' });
assert.match(online.text, /已在线/);
assert.match(online.style, /#e6f4ea/);
const offline = portalBadge({ state: 'offline' });
assert.match(offline.text, /离线/);
assert.match(offline.style, /#fef7e0/);
const nightPause = portalBadge({ state: 'night_pause' });
assert.match(nightPause.text, /夜间暂停中/);
assert.match(nightPause.style, /#f1f3f4/);

// The worker may sleep indefinitely after a manual login with auto-login disabled.
// Reuse the same status snapshot to check the boundary on the router's clock.
const stale = Object.freeze({ state: 'cooldown', until: 1000 });
const active = portalBadge(stale, 999);
assert.match(active.text, /认证冷却/);
assert.match(active.style, /#fce8e6/);
for (const now of [1000, 1001, undefined]) {
    const expired = portalBadge(stale, now);
    assert.match(expired.text, /冷却已到期/);
    assert.match(expired.style, /#fef7e0/);
}
assert.match(portalBadge({ state: 'cooldown' }, 1001).style, /#fce8e6/);
assert.match(portalBadge({ state: 'night_pause', until: 1000 }, 1001).text, /夜间暂停中/);

const defaultTree = page.renderDiagnosticsBox({
    config: { enabled: true, doh_block: false, upstream_doh: false, ua_rewrite: false, ttl_mode: '128', ipid_mode: 'inc' },
    runtime: { wan_dns: [ '10.1.1.10' ] },
    counters: { ttl_postrouting: { loaded: true, packets: 10 }, ipid_postrouting: { loaded: true, packets: 10 } },
    portal: { state: 'online' }
});
const defaultText = flattenText(defaultTree);
assert.match(defaultText, /放行客户端 DoH（默认）/);
const dnsBadge = findSpans(defaultTree).find(s => /放行客户端 DoH/.test(s.text));
assert.ok(dnsBadge && /#e6f4ea/.test(dnsBadge.style), 'default doh_block=0 should display green ok badge');
