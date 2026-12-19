'use strict';

// Only the HTTP boundary is replaced. These fixtures contain no live identifiers.
import { authenticate, extract_assets } from '../files/usr/share/campus-portal/portal.uc';
import { request } from '../files/usr/share/campus-portal/http.uc';
import { active, interval, jitter, rand_range, valid_time, night_until, normalize_holidays } from '../files/usr/share/campus-portal/control.uc';

const origin = 'http://10.1.110.2';
const query = 'wlanuserip=10.0.0.7&wlanacname=Lab%2BAC&vlan=7&hostname=a%20b&rand=abcd&url=';
const login = origin + '/portal.do?' + query;
const logout = origin + '/portalLogout.do?wlanuserip=10.0.0.7&wlanacname=Lab%2BAC&username=test&vlan=7';
const cfg = { username: 'test', password: "a'&+ %?#测" };
const info = {
	authByRas: false,
	local: { uuid: 'decoy' },
	portalForm: { wlanuserip: '10.0.0.7', wlanacname: 'Lab+AC', mac: '00:11:22:33:44:55', vlan: '7' },
	serverForm: { serverip: '10.1.110.3', portalVer: 1 },
	portalconfig: { timestamp: 123456, uuid: 'real/u', id: 9, tname: 'zhongshanlg-pc', listpasscode: '0' }
};
let calls, count = 0;

function check(value, message) {
	assert(value, message);
	count++;
}

function run(action, first, answer, config, creds) {
	calls = [];
	return authenticate(action, creds ?? cfg, function(url, ref, xhr, post) {
		push(calls, { url, ref, xhr, post });
		if (length(calls) == 1)
			return first;
		if (url == 'http://10.0.0.1/')
			return { status: 200, body: '<script>location.href="' + login + '"</script>' };
		if (index(url, origin + '/PortalJsonAction.do?') == 0)
			return { status: 200, body: sprintf('%J', config ?? info) };
		if (index(url, origin + '/quickauth') == 0)
			return type(answer) == 'string' ? { status: 200, body: answer }
				: (answer?._raw ? answer._raw : { status: 200, body: sprintf('%J', answer ?? { code: 0 }) });
		return { status: 200, body: '<html></html>' };
	});
}

let js = { status: 200, body: '<script>location.replace("' + login + '"+encodeURIComponent("http://3.3.3.3/"));</script>' };
let logged = { status: 302, location: logout };
let page = { status: 302, location: login + '#login' };

check(!request('invalid\nurl = "invalid"'), 'unsafe curl config');
check(run('invalid', js).state == 'error' && !length(calls), 'invalid command');
check(run('login', js).state == 'online', 'gateway JS');
check(length(calls) == 4 && calls[0].url == 'http://3.3.3.3/', 'fixed entry');
let url = login + 'http%3A%2F%2F3.3.3.3%2F';
check(calls[1].url == url && calls[1].ref == calls[0].url, 'encoded return URL');
check(calls[2].url == origin + '/PortalJsonAction.do?' + query + 'http%3A%2F%2F3.3.3.3%2F&viewStatus=1', 'query');
let auth = calls[3];
check(auth.xhr && auth.ref == url && !auth.post && index(auth.url, origin + '/quickauth.do?') == 0, 'GET and referer');
for (let field in ['userid=test', 'passwd=a%27%26%2B%20%25%3F%23%E6%B5%8B', 'wlanacname=Lab%2BAC',
	'mac=00%3A11%3A22%3A33%3A44%3A55', 'version=1', 'portalpageid=9', 'hostname=a%20b', 'uuid=real%2Fu'])
	check(index(auth.url, field) >= 0, 'missing form field ' + split(field, '=')[0]);

info.portalconfig.tname = 'zhongshanlg-mobile';
info.portalconfig.id = 2;
check(run('login', page).state == 'not_desktop' && length(calls) == 3, 'no password to mobile page');
check(run('logout', logged).state == 'offline', 'allow logout of existing mobile session');
info.portalconfig.id = 1;
check(run('login', page).state == 'not_desktop' && length(calls) == 3, 'mobile template wins over old ID');
info.portalconfig.tname = null;
info.portalconfig.id = '2';
check(run('login', page).state == 'not_desktop' && length(calls) == 3, 'unnamed mobile page');
info.portalconfig.id = '1';
check(run('login', page).state == 'online' && index(calls[3].url, 'portalpageid=1&') >= 0, 'unnamed desktop page');
info.portalconfig.tname = 'zhongshanlg-pc';
check(run('login', logged).state == 'online' && length(calls) == 1, 'already online');
check(run('login', { status: 302, location: 'http://10.0.0.1/' }).state == 'online' && length(calls) == 5, 'gateway hop');
check(run('check', page).state == 'offline' && length(calls) == 1, 'check must never log in');
check(run('check', { status: 200, body: '<meta http-equiv="refresh" content="0; url=' + logout + '">' }).state == 'online', 'meta redirect');
check(run('login', page, { code: '201' }).state == 'online' && index(calls[1].url, '#') < 0, '302, fragment, code 201');
check(run('login', page, { code: -1, message: '禁用认证30分钟' }).wait == 1860, 'cooldown');
let cd_null = run('login', page, { code: null, message: '发现您当前网络环境存在代理行为,禁用认证30分钟' });
check(cd_null.state == 'cooldown' && cd_null.wait == 1860 && cd_null.code == null, 'cooldown with null code');
let cd_str = run('login', page, { code: 'fail', msg: '发现您当前网络环境存在代理行为,禁用认证30分钟' });
check(cd_str.state == 'cooldown' && cd_str.wait == 1860 && cd_str.code == null, 'cooldown with non-numeric code and msg field');
let cd_html = run('login', page, '<html>发现您当前网络环境存在代理行为,禁用认证30分钟</html>');
check(cd_html.state == 'cooldown' && cd_html.wait == 1860, 'cooldown with non-JSON body');
let cd_403 = run('login', page, { _raw: { status: 403, body: '发现您当前网络环境存在代理行为,禁用认证30分钟' } });
check(cd_403.state == 'cooldown' && cd_403.wait == 1860, 'cooldown with non-200 body');
let cd_disc = run('login', { status: 200, body: '发现您当前网络环境存在代理行为,禁用认证30分钟' });
check(cd_disc.state == 'cooldown' && cd_disc.wait == 1860 && length(calls) == 1, 'cooldown on entry page');
check(run('login', page, { code: -1, message: '禁用认证0分钟' }).wait == 1860, 'zero cooldown falls back to 30m');
check(run('login', page, { code: -1, message: '禁用认证999小时' }).wait == 86460, 'excessive cooldown capped to 24h');
check(run('login', page, { code: -1, message: '稍后再试30秒' }).wait == 90, 'short cooldown in seconds');
check(run('login', page, { code: '1000001', message: '密码错误' }).state == 'rejected', '7-digit numeric error code');
check(run('login', page, { code: -1, message: '密码错误' }).state == 'rejected', 'password denial');
check(run('login', page, { code: 237 }).state == 'binding', 'binding');
check(run('login', page, { code: null }).state == 'bad_reply', 'null code');
check(run('login', page, {}, {}, {}).state == 'missing' && length(calls) == 1, 'missing password');
check(run('login', null).state == 'unreachable', 'no reply');
check(run('login', { status: 200, body: '该时间段不在可用区间' }).state == 'maintenance', 'maintenance');
for (let bad in [login + '"', login + '\\', 'http://example.invalid/?url=' + login,
	'http://10.1.110.2@example.invalid/portal.do?' + query, origin + '/portal.do?rand=1'])
	check(run('login', { status: 302, location: bad }).state == 'unexpected' && length(calls) == 1, 'invalid destination');

check(run('logout', page).state == 'offline' && length(calls) == 1, 'already offline');
check(run('logout', logged).state == 'offline' && length(calls) == 4, 'logout');
check(calls[3].url == origin + '/quickauthdisconn.do' && index(calls[2].url, 'viewStatus=2') > 0, 'logout endpoints');
check(index(calls[3].post, 'portaltype=&userid=test') > 0 && index(calls[3].post, 'passwd') < 0, 'logout form');
check(run('logout', logged, { code: 1 }).state == 'logout_failed', 'logout error');
check(run('logout', logged, null, null, { username: 'other' }).state == 'other_account' && length(calls) == 1, 'identity guard');
check(run('login', page, null, {}).state == 'bad_config' && length(calls) == 3, 'invalid JSON shape');
info.authByRas = true;
check(run('login', page).state == 'interactive' && length(calls) == 3, 'unsupported auth mode');
info.authByRas = false;
info.portalconfig.listpasscode = '1';
check(run('login', page).state == 'interactive' && length(calls) == 3, 'captcha');

let schedule = { active_start: '22:00', active_end: '06:00', day_0: '1' };
check(active(schedule, { wday: 7, hour: 0, min: 8 }), 'Sunday overnight');
check(!active(schedule, { wday: 7, hour: 6, min: 0 }), 'exclusive end');
check(!active(schedule, { wday: 1, hour: 22, min: 0 }), 'wrong day');
check(active({}, { wday: 3, hour: 10, min: 0 }), 'unset weekdays');
check(interval('') == 90 && interval('2') == 90 && interval('3600') == 3600, 'interval');
let jvals = [];
for (let s = 0; s < 63; s++)
	push(jvals, jitter(90, s));
let jmin = 999, jmax = 0;
for (let v in jvals) {
	if (v < jmin) jmin = v;
	if (v > jmax) jmax = v;
}
check(jmin == 59 && jmax == 121, 'jitter spans both sides +-35%');
check(jitter(3600, 2520) == 3600 && jitter(3000, 2100) == 3600, 'positive jitter respects one hour cap');
check(jitter(3600, 0) == 2340, 'negative jitter still applies at the cap');
check(rand_range(3000, 7000, 0) == 3000 && rand_range(3000, 7000, 4000) == 7000, 'rand_range bounds');

// Same-origin static asset extraction and browser prelude simulation
let sample_html = '<link rel="stylesheet" href="/css/base.css?v=1">' +
	'<script src="js/portalUtil.js"></script>' +
	'<script src="http://10.1.110.2/js/extra.js#frag"></script>' +
	'<link href="http://evil.invalid/steal.css">' +
	'<script src="//evil.invalid/steal.js"></script>' +
	'<script src="/../secret.js"></script>' +
	'<img src="/banner.jpg">' +
	'<link href="/css/base.css?v=1">';
let assets = extract_assets(sample_html);
check(length(assets) == 3, 'same-origin deduplicated css/js assets only');
check(assets[0].url == origin + '/css/base.css?v=1' && assets[0].mode == 'css', 'css asset');
check(assets[1].url == origin + '/js/portalUtil.js' && assets[1].mode == 'js', 'relative js asset');
check(assets[2].url == origin + '/js/extra.js' && assets[2].mode == 'js', 'fragment stripped');

let pcalls = [], pauses = [];
info.portalconfig.listpasscode = '0';
let pres = authenticate('login', cfg, function(u, ref, mode, post) {
	push(pcalls, { url: u, ref: ref, mode: mode, post: post });
	if (u == 'http://3.3.3.3/')
		return page;
	if (index(u, origin + '/portal.do?') == 0)
		return { status: 200, body: sample_html };
	if (index(u, origin + '/PortalJsonAction.do?') == 0)
		return { status: 200, body: sprintf('%J', info) };
	if (index(u, origin + '/quickauth.do?') == 0)
		return { status: 200, body: '{"code":0}' };
	return { status: 200, body: '' };
}, function(lo, hi) {
	push(pauses, [lo, hi]);
	return true;
});
check(pres.state == 'online', 'prelude login succeeds');
check(length(pcalls) == 7, 'entry + portal.do + 3 assets + json + quickauth');
check(pcalls[2].url == origin + '/css/base.css?v=1' && pcalls[2].mode == 'css' && pcalls[2].ref == login, 'asset referer and mode');
check(length(pauses) == 4 && pauses[3][0] == 3000 && pauses[3][1] == 7000, 'asset + pre-auth pauses');

let aborted = authenticate('login', cfg, function(u) {
	if (u == 'http://3.3.3.3/') return page;
	if (index(u, origin + '/PortalJsonAction.do?') == 0) return { status: 200, body: sprintf('%J', info) };
	return { status: 200, body: '<html></html>' };
}, () => false);
check(aborted.state == 'aborted', 'pause abort prevents credential submission');
check(!valid_time('24:00') && valid_time('00:09'), 'time validation');

function stamp(month, day, hour, minute, year) {
	return timelocal({ year: year ?? 2026, mon: month, mday: day, hour, min: minute });
}
let monday = stamp(12, 21, 6, 30);
check(!night_until({}, stamp(12, 18, 23, 30)), 'Friday night');
check(!night_until({}, stamp(12, 19, 3, 0)), 'Saturday morning');
check(!night_until({}, stamp(12, 19, 23, 59)), 'Saturday night');
check(!night_until({}, stamp(12, 20, 0, 1)), 'Sunday morning');
check(!night_until({}, stamp(12, 20, 23, 29) + 59), 'last second before cutoff');
check(night_until({}, stamp(12, 20, 23, 30)) == monday, 'Sunday cutoff');
check(night_until({}, stamp(12, 21, 0, 0)) == monday, 'midnight');
check(night_until({}, monday - 1) == monday, 'last second before recovery');
check(!night_until({}, monday), 'exact recovery');
check(night_until({}, stamp(11, 30, 23, 30)) == stamp(12, 1, 6, 30), 'month boundary');
check(!night_until({}, stamp(12, 31, 23, 30)), 'holiday across year boundary');
check(!night_until({}, stamp(1, 1, 6, 0, 2027)), 'holiday morning');
check(night_until({}, stamp(1, 3, 23, 30, 2027)) == stamp(1, 4, 6, 30, 2027), 'end of holiday');
check(!night_until({}, stamp(6, 8, 23, 30, 2027)), 'single holiday');
check(!night_until({}, stamp(9, 30, 23, 40)), 'National Day eve');
check(!night_until({night_pause:'0'}, monday - 1), 'night schedule disabled');
check(night_until({resume_time:'07:10'}, monday) == monday + 2400, 'custom recovery');
let extra = normalize_holidays('2026-12-21\n2026-12-23~2026-12-25, 2028-02-29');
check(extra == '2026-12-21 2026-12-23~2026-12-25 2028-02-29', 'normalize extra holidays');
check(!night_until({extra_holidays: extra}, monday - 1), 'school holiday');
check(!night_until({extra_holidays: extra}, stamp(12, 22, 23, 31)), 'school holiday range start');
check(!night_until({extra_holidays: extra}, stamp(12, 25, 2, 0)), 'school holiday range end');
for (let bad in ['2027-02-29', '2027-04-31', '2027-01-09~2027-01-08', 'invalid', '2027-01-03~'])
	check(normalize_holidays(bad) == null, 'invalid date: ' + bad);
printf('Campus portal: %d checks passed\n', count);
