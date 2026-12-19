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
	if (!target && match(response.body, /不在可用|可用区间|时间段|暂停|停机|维护/))
		return { state: 'maintenance' };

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

function read_json(response) {
	if (response?.status == 200) {
		try {
			let data = json(response.body);
			if (type(data) == 'object')
				return data;
		} catch (e) { }
	}
	return null;
}

function result(reply, logout) {
	let code = '' + (reply?.code ?? '');
	if (!match(code, /^-?[0-9]{1,6}$/))
		return { state: 'bad_reply' };
	if (code == '0' || (!logout && code == '201'))
		return { state: logout ? 'offline' : 'online', code: code };

	// Keep remote messages out of status, RPC and logs. They can echo user data.
	let msg = type(reply.message) == 'string' ? reply.message : '';
	if (match(msg, /禁用|禁止认证|代理行为|封禁|锁定|稍后再试|尝试过于频繁/)) {
		let duration = match(msg, /([0-9]+)[ \t]*(分钟|小时|秒)/);
		let seconds = duration ? int(duration[1], 10) *
			(duration[2] == '小时' ? 3600 : duration[2] == '分钟' ? 60 : 1) : 1800;
		return { state: 'cooldown', code: code, wait: seconds + 60 };
	}
	if (logout)
		return { state: 'logout_failed', code: code };
	if (match(code, /^23[678]$/))
		return { state: 'binding', code: code };
	if (match(msg, /不在可用|可用区间|时间段|停机|维护/))
		return { state: 'maintenance', code: code };
	if (code == '-1' && match(msg, /超时|系统繁忙|网络异常/))
		return { state: 'unreachable', code: code };
	return { state: 'rejected', code: code };
}

// The same operation runs for a scheduled check and a manual login. A read-only
// check ends at discovery. Logout always uses a fresh session for this account.
function authenticate(action, cfg, request) {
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

	if (request(page.url, page.from)?.status != 200)
		return { state: 'page_failed' };
	let url = ORIGIN + '/PortalJsonAction.do?' + q + '&viewStatus=' + (logout ? '2' : '1');
	let info = read_json(request(url, page.url, true));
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
		return result(read_json(request(ORIGIN + '/quickauthdisconn.do', page.url, true, post)), true);
	}

	if (!config?.timestamp || !config.uuid || config.id == null || !mac)
		return { state: 'bad_config' };
	// Keep the server-issued page ID paired with its timestamp and UUID.
	// If the template name is absent, only page 1 is known to be desktop.
	if (config.tname ? !match(config.tname, /-pc$/i) : ('' + config.id) !== '1')
		return { state: 'not_desktop' };
	if (info.authByRas !== false || (config.listpasscode && config.listpasscode != '0'))
		return { state: 'interactive' };
	let data = form({
		userid: cfg.username, passwd: cfg.password, wlanuserip: client.wlanuserip,
		wlanacname: client.wlanacname, wlanacIp: server.serverip,
		ssid: client.ssid || param(q, 'ssid'), vlan: client.vlan ?? param(q, 'vlan'),
		mac: mac, version: server.portalVer, portalpageid: config.id,
		timestamp: config.timestamp, uuid: config.uuid, portaltype: '0',
		hostname: param(q, 'hostname'), bindCtrlId: ''
	});
	return result(read_json(request(ORIGIN + '/quickauth.do?' + data, page.url, true)), false);
}

export { authenticate };
