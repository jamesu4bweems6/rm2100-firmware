'use strict';

import { popen, readfile, unlink } from 'fs';
import { DIR } from './control.uc';

// The portal assigns curl's default User-Agent to the mobile template.
// Use the same desktop client on every request in a session.
const DESKTOP_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) CampusPortal/1.0';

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

function request(url, ref, xhr, post) {
	// Quoted curl config values must not introduce another option or URL.
	for (let value in [url, ref, post])
		if (value && match(value, /[^!-~]|["\\]/))
			return null;
	let input = 'user-agent = "' + DESKTOP_UA + '"\nurl = "' + url + '"\n';
	if (ref)
		input += 'referer = "' + ref + '"\n';
	if (xhr)
		input += 'header = "X-Requested-With: XMLHttpRequest"\nheader = "Accept: application/json"\n';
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

export { request, clear_session };
