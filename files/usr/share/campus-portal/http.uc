'use strict';

import { popen, readfile, unlink } from 'fs';
import { DIR } from './control.uc';

// Match a current desktop Chrome browser (aligned with HAR capture and router
// TTL=128 / tcp_timestamps=0 persona). Using curl's default or a custom UA
// triggers mobile templates or campus anti-proxy ("代理行为") bans.
const DESKTOP_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36';

const ACCEPT = {
	nav: 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
	xhr: 'application/json, text/javascript, */*; q=0.01',
	css: 'text/css,*/*;q=0.1',
	js: '*/*'
};

// No URL, form value, cookie or header is part of the command line. Do not use
// -L (credential replay), a proxy, curlrc, or a shared browser cookie store.
const CURL = 'cd ' + DIR + ' && umask 077 && exec curl -q --silent --globoff ' +
	'--noproxy "*" --proto =http --compressed --connect-timeout 4 --max-time 10 ' +
	'--max-filesize 262144 --cookie jar --cookie-jar jar --dump-header headers ' +
	'--output body --config - 2>/dev/null';

function clear_session() {
	for (let name in ['jar', 'headers', 'body'])
		unlink(DIR + '/' + name);
}

function request(url, ref, mode, post) {
	// Quoted curl config values must not introduce another option or URL.
	for (let value in [url, ref, post])
		if (value && match(value, /[^!-~]|["\\]/))
			return null;
	let kind = mode === true ? 'xhr' : (ACCEPT[mode] ? mode : 'nav');
	let input = 'user-agent = "' + DESKTOP_UA + '"\n' +
		'header = "Accept: ' + ACCEPT[kind] + '"\n' +
		'header = "Accept-Language: zh-CN,zh;q=0.9"\n' +
		'url = "' + url + '"\n';
	if (ref)
		input += 'referer = "' + ref + '"\n';
	if (kind == 'nav')
		input += 'header = "Upgrade-Insecure-Requests: 1"\n';
	if (kind == 'xhr')
		input += 'header = "X-Requested-With: XMLHttpRequest"\n';
	if (post != null)
		input += 'data = "' + post + '"\n';

	let pipe = popen(CURL, 'w');
	if (!pipe)
		return null;
	let sent = pipe.write(input);
	let rc = pipe.close();
	if (sent !== length(input) || rc !== 0)
		return null;

	let headers = readfile(DIR + '/headers', 32768) || '';
	let status = match(headers, /^HTTP\/[0-9.]+ ([0-9]{3})/);
	let location = match(headers, /\nLocation:[ \t]*([^\r\n]+)/i);
	if (!status)
		return null;
	return { status: int(status[1]), location: trim(location?.[1] || ''),
		body: readfile(DIR + '/body', 262144) || '' };
}

// Steady-state connectivity check: avoids polling http://3.3.3.3/ while online.
// On this campus network both unauthenticated and nightly-maintenance states
// block DNS resolution, so resolving + pinging a domain confirms online state.
function check_online() {
	let pipe = popen('exec ping -c 1 -W 4 qq.com >/dev/null 2>&1', 'r');
	return pipe ? pipe.close() === 0 : false;
}

export { DESKTOP_UA, request, clear_session, check_online };
