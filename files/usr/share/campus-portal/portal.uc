'use strict';

// Only these absolute addresses may receive requests. Never execute page scripts
// or follow redirects returned by the credential endpoint.
const ENTRY = 'http://3.3.3.3/';
const GATEWAY = 'http://10.0.0.1/';
const ORIGIN = 'http://10.1.110.2';

function encode(value) {
	let s = '' + (value ?? ''), out = '';
	// ucode strings are byte sequences, including UTF-8 form values.
	for (let i = 0; i < length(s); i++) {
		let b = ord(s, i);
		out += (b >= 48 && b <= 57) || (b >= 65 && b <= 90) || (b >= 97 && b <= 122)
			|| index('-._~', chr(b)) >= 0 ? chr(b) : sprintf('%%%02X', b);
	}
	return out;
}

function form(fields) {
	let pairs = [];
	for (let key, value in fields)
		push(pairs, key + '=' + encode(value));
	return join('&', pairs);
}

function param(query, name) {
	for (let pair in split(query, '&')) {
		if (index(pair, name + '=') == 0)
			return replace(replace(substr(pair, length(name) + 1), /\+/g, ' '),
				/%([0-9a-fA-F]{2})/g, (all, hex) => hexdec(hex));
	}
	return '';
}

function redirect(response, from) {
	if (response.status >= 300 && response.status < 400)
		return response.location;
	if (response.status != 200)
		return null;
	let html = replace(response.body, /&amp;/g, '&');
	let js = match(html, /location[ \t]*(\.(replace|assign)[ \t]*\(|(\.href)?[ \t]*=)[ \t]*["']([^"']+)["']/);
	if (js) {
		let target = js[4];
		// The gateway appends the original request URL at runtime.
		if (match(target, /[?&]url=$/) && match(html, /\+[ \t]*encodeURIComponent\(/)) {
			let literal = match(html, /encodeURIComponent\(["']([^"']+)["']\)/);
			target += encode(literal ? literal[1] : from);
		}
		return target;
	}
	return match(html, /<meta[^>]+content=["'][0-9]+;[ \t]*url=([^"' >]+)/i)?.[1];
}

function json_object(body) {
	try {
		let data = json(body);
		if (type(data) == 'object')
			return data;
	} catch (e) { }
	return null;
}

// Error pages can be plain text, HTML or JSON, including on HTTP 403.
// Keep remote messages out of status, RPC and logs. They can echo user data.
function notice(body, reply) {
	let text = reply ? join('\n', filter([reply.message, reply.msg], s => type(s) == 'string')) : (body || '');
	return replace(text, /<[^>]+>|&nbsp;/gi, ' ');
}

const MAINTENANCE = /不在可用|可用区间|时间段|暂停|停机|维护/;
const RESTRICTION = '(禁用认证|禁止认证|禁止登录|代理行为|封禁|被锁定|' +
	'(账号|帐号|账户|认证|登录)(已被|已|被)?(禁用|锁定)|(尝试|认证|登录)过于频繁)';
const RESTRICTED = regexp(RESTRICTION);
const PERIOD = '([0-9]+[ \t]*(天|小时|分钟|秒)[ \t]*)+';
const WAIT_AFTER = regexp('(' + RESTRICTION + '|禁用|锁定|稍后再试)' +
	'([ \t:]|：|期|为|((,|，)[ \t]*)?(时长|时间|剩余|还有))*' + PERIOD, 'g');
const WAIT_BEFORE = regexp(PERIOD + '(内' + RESTRICTION + '|后(重试|再试|再登录|再认证))', 'g');
const UNIT_SECONDS = { '天': 86400, '小时': 3600, '分钟': 60, '秒': 1 };

function period_seconds(text) {
	let total = 0;
	for (let part in match(text, /([0-9]+)[ \t]*(天|小时|分钟|秒)/g)) {
		if (length(part[1]) > 10)
			return 0;
		total += int(part[1], 10) * UNIT_SECONDS[part[2]];
	}
	// deadline() persists up to ten decimal digits of Unix time.
	return total + 60 + time() <= 9999999999 ? total : 0;
}

function cooldown_info(text, code) {
	let restricted = match(text, RESTRICTED);
	if (!restricted && match(text, MAINTENANCE))
		return null;

	// A page refresh timer such as "5秒后重试" alone is not an account restriction.
	// Sum adjacent units and honor the longer wait if both message fields specify one.
	let seconds = 0;
	for (let pattern in (restricted ? [WAIT_AFTER, WAIT_BEFORE] : [WAIT_AFTER])) {
		for (let period in match(text, pattern) || []) {
			let total = period_seconds(period[0]);
			if (total > seconds)
				seconds = total;
		}
	}
	if (!restricted && !seconds)
		return null;
	let out = { state: 'cooldown', wait: (seconds || 1800) + 60 };
	if (code != null)
		out.code = code;
	return out;
}

function discover(request) {
	let from = ENTRY;
	let response = request(from);
	if (!response)
		return { state: 'unreachable' };
	let target = redirect(response, from);
	if (target == GATEWAY || target == 'http://10.0.0.1') {
		from = GATEWAY;
		response = request(from, ENTRY);
		if (!response)
			return { state: 'unreachable' };
		target = redirect(response, from);
	}
	if (!target) {
		let text = notice(response.body, json_object(response.body));
		let cd = cooldown_info(text, null);
		if (cd)
			return cd;
		if (match(text, MAINTENANCE))
			return { state: 'maintenance' };
	}

	target = split(target || '', '#')[0];
	if (index(target, ORIGIN + '/') != 0)
		return { state: 'unexpected' };
	let parts = match(substr(target, length(ORIGIN)), /^\/(portal|portalLogout)\.do\?([!-~]+)$/);
	if (!parts || length(target) > 4096 || match(target, /["\\]/) ||
	    !param(parts[2], 'wlanuserip') || !param(parts[2], 'wlanacname'))
		return { state: 'unexpected' };
	return { state: parts[1] == 'portalLogout' ? 'online' : 'offline',
		url: target, query: parts[2], from: from };
}

function result(response, logout) {
	let reply = json_object(response?.body);
	let code = '' + (reply?.code ?? '');
	let valid_code = response?.status == 200 && match(code, /^-?[0-9]{1,8}$/);
	if (valid_code && (code == '0' || (!logout && code == '201')))
		return { state: logout ? 'offline' : 'online', code: code };

	let msg = notice(response?.body, reply);
	let cd = cooldown_info(msg, valid_code ? code : null);
	if (cd)
		return cd;

	if (!valid_code)
		return { state: match(msg, MAINTENANCE) ? 'maintenance' : 'bad_reply' };
	if (logout)
		return { state: 'logout_failed', code: code };
	if (match(code, /^23[678]$/))
		return { state: 'binding', code: code };
	if (match(msg, MAINTENANCE))
		return { state: 'maintenance', code: code };
	// Only a definitive denial should put the worker on hold for an extended code.
	if (match(msg, /(密码|口令|账号|帐号|用户名)(错误|有误|不正确|不匹配|不存在)|认证被拒绝/))
		return { state: 'rejected', code: code };
	if (match(msg, /超时|系统繁忙|服务(器)?繁忙|网络异常|稍后再试/))
		return { state: 'unreachable', code: code };
	if (match(code, /^-?[0-9]{7,8}$/))
		return { state: 'bad_reply', code: code };
	return { state: 'rejected', code: code };
}

// Extract up to 8 same-origin CSS/JS asset URLs from portal.do HTML so the
// login session matches a real browser loading the portal page before XHR.
function extract_assets(html) {
	if (type(html) != 'string' || !length(html))
		return [];
	let out = [], seen = {};
	let matches = match(html, /(href|src)[ \t]*=[ \t]*["']([^"'<> \t\r\n]+)["']/gi);
	if (!matches)
		return out;
	for (let m in matches) {
		let raw = split(replace(m[2], /&amp;/g, '&'), '#')[0];
		let base = split(raw, '?')[0];
		let kind = match(base, /\.css$/i) ? 'css' : (match(base, /\.js$/i) ? 'js' : null);
		if (!kind)
			continue;
		let url = null;
		if (index(raw, ORIGIN + '/') == 0)
			url = raw;
		else if (substr(raw, 0, 1) == '/' && substr(raw, 0, 2) != '//')
			url = ORIGIN + raw;
		else if (!match(raw, /^[a-zA-Z][a-zA-Z0-9+.-]*:/) && substr(raw, 0, 2) != '//')
			url = ORIGIN + '/' + raw;
		if (!url || length(url) > 1024 || match(url, /[^!-~]|["\\]|(^|\/)\.\.(\/|$)/) || seen[url])
			continue;
		seen[url] = true;
		push(out, { url: url, mode: kind });
		if (length(out) >= 8)
			break;
	}
	return out;
}

// The same operation runs for a scheduled check and a manual login. A read-only
// check ends at discovery. Logout always uses a fresh session for this account.
function authenticate(action, cfg, request, pause) {
	if (action !== 'check' && action !== 'login' && action !== 'logout')
		return { state: 'error' };
	let page = discover(request);
	let logout = action == 'logout';
	let online = page.state == 'online';
	if (!online && page.state != 'offline')
		return page;
	let q = page.query;
	let account = param(q, 'username') || param(q, 'userId');
	if (online && account && cfg.username && account !== cfg.username)
		return { state: 'other_account' };
	if (action == 'check' || online != logout)
		return { state: page.state };
	if (!cfg.username || (!logout && !cfg.password))
		return { state: 'missing' };
	if (logout && account !== cfg.username)
		return { state: 'other_account' };

	let portal_page = request(page.url, page.from, 'nav');
	if (portal_page?.status != 200)
		return { state: 'page_failed' };
	if (!logout) {
		for (let asset in extract_assets(portal_page.body)) {
			request(asset.url, page.url, asset.mode);
			if (pause && pause(200, 700) === false)
				return { state: 'aborted' };
		}
	}
	let url = ORIGIN + '/PortalJsonAction.do?' + q + '&viewStatus=' + (logout ? '2' : '1');
	let response = request(url, page.url, 'xhr');
	let info = response?.status == 200 ? json_object(response.body) : null;
	let client = info?.portalForm, server = info?.serverForm, config = info?.portalconfig;
	if (!server?.serverip || server.portalVer == null || !client?.wlanuserip ||
	    client.wlanuserip !== param(q, 'wlanuserip') || client.wlanacname !== param(q, 'wlanacname'))
		return { state: 'bad_config' };

	let mac = client.mac || param(q, 'mac');
	if (logout) {
		let post = form({
			wlanacip: server.serverip, wlanuserip: client.wlanuserip,
			wlanacname: client.wlanacname, version: server.portalVer,
			portaltype: param(q, 'portaltype'), userid: cfg.username, mac: mac,
			groupId: param(q, 'groupId') || (info.groupId ?? '')
		});
		return result(request(ORIGIN + '/quickauthdisconn.do', page.url, 'xhr', post), true);
	}

	if (!config?.timestamp || !config.uuid || config.id == null || !mac)
		return { state: 'bad_config' };
	// Keep the server-issued page ID paired with its timestamp and UUID.
	// If the template name is absent, only page 1 is known to be desktop.
	if (config.tname ? !match(config.tname, /-pc$/i) : ('' + config.id) !== '1')
		return { state: 'not_desktop' };
	if (info.authByRas !== false || (config.listpasscode && config.listpasscode != '0'))
		return { state: 'interactive' };
	// Mimic human form-fill delay before submitting credentials.
	if (pause && pause(3000, 7000) === false)
		return { state: 'aborted' };
	let data = form({
		userid: cfg.username, passwd: cfg.password, wlanuserip: client.wlanuserip,
		wlanacname: client.wlanacname, wlanacIp: server.serverip,
		ssid: client.ssid || param(q, 'ssid'), vlan: client.vlan ?? param(q, 'vlan'),
		mac: mac, version: server.portalVer, portalpageid: config.id,
		timestamp: config.timestamp, uuid: config.uuid, portaltype: '0',
		hostname: param(q, 'hostname'), bindCtrlId: ''
	});
	return result(request(ORIGIN + '/quickauth.do?' + data, page.url, 'xhr'), false);
}

export { authenticate, extract_assets };
