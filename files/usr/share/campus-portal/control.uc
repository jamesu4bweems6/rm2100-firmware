'use strict';

import { open, readfile, writefile, rename, unlink } from 'fs';

const DIR = '/var/run/campus-portal';
const DEADLINE = '/etc/campus-auth.banuntil';
const MAX_INTERVAL = 3600;

// Serialize settings, explicit actions and scheduled requests across rpcd and
// the worker. A process exit releases the kernel lock, including after a crash.
function acquire() {
	let fd = open(DIR + '/lock', 'a');
	if (fd && fd.lock('xn'))
		return fd;
	fd?.close();
	return null;
}

function save_file(path, value) {
	let tmp = path + '.new';
	if (writefile(tmp, value) === length(value) && rename(tmp, path))
		return true;
	unlink(tmp);
	return false;
}

function deadline() {
	let until = 0;
	for (let path in [DEADLINE, DIR + '/until', '/tmp/campus-auth.banuntil']) {
		let value = trim(readfile(path, 32) || '');
		if (match(value, /^[0-9]{1,10}$/) && int(value, 10) > until)
			until = int(value, 10);
	}
	return until;
}

function interval(value) {
	return match(value || '', /^[0-9]{2,4}$/) && int(value, 10) >= 30 &&
		int(value, 10) <= MAX_INTERVAL ? int(value, 10) : 90;
}

function random_int() {
	let f = open('/dev/urandom', 'r');
	if (f) {
		let bytes = f.read(2);
		f.close();
		if (bytes && length(bytes) == 2)
			return ord(bytes, 0) * 256 + ord(bytes, 1);
	}
	let c = clock(true);
	return (c[1] + c[0] * 13) & 0xffff;
}

function rand_range(min, max, seed) {
	if (max <= min)
		return min;
	let r = seed != null ? int(seed, 10) : random_int();
	if (r < 0)
		r = -r;
	return min + (r % (max - min + 1));
}

// Apply +-35% jitter to periodic polling intervals to avoid fixed-cadence signatures.
function jitter(base, seed) {
	let n = int(base, 10);
	if (!n || n < 15)
		n = 90;
	let span = int(n * 7 / 20);
	if (span < 1)
		span = 1;
	let delta = rand_range(0, span * 2, seed) - span;
	let out = n + delta;
	if (out > MAX_INTERVAL)
		return MAX_INTERVAL;
	return out >= 15 ? out : 15;
}

function valid_time(value) {
	return !value || !!match(value, /^([01][0-9]|2[0-3]):[0-5][0-9]$/);
}

// State Council holiday notices 国办发明电〔2025〕7号 and 〔2026〕10号.
// The campus keeps Friday and Saturday nights open even on make-up weekends.
const HOLIDAYS = [
	'2026-01-01~2026-01-03', '2026-02-15~2026-02-23', '2026-04-04~2026-04-06',
	'2026-05-01~2026-05-05', '2026-06-19~2026-06-21', '2026-09-25~2026-09-27',
	'2026-10-01~2026-10-07',
	'2027-01-01~2027-01-03', '2027-02-05~2027-02-13', '2027-04-03~2027-04-05',
	'2027-05-01~2027-05-05', '2027-06-09', '2027-09-15', '2027-10-01~2027-10-07'
];

function calendar_date(d) {
	return sprintf('%04d-%02d-%02d', d.year, d.mon, d.mday);
}

function normalize_holidays(text) {
	if (!text)
		return '';
	if (length(text) > 2048)
		return null;
	let dates = trim(replace(text, /[ \t\r\n,，]+/g, ' '));
	if (!dates)
		return '';
	for (let entry in split(dates, ' ')) {
		let range = split(entry, '~');
		if (length(range) > 2 || (length(range) == 2 && range[0] > range[1]))
			return null;
		for (let date in range) {
			let m = match(date, /^(20[0-9]{2})-([0-9]{2})-([0-9]{2})$/);
			if (!m)
				return null;
			let stamp = timegm({ year: int(m[1]), mon: int(m[2], 10), mday: int(m[3], 10) });
			if (stamp == null || calendar_date(gmtime(stamp)) != date)
				return null;
		}
	}
	return dates;
}

function holiday(day, entries) {
	for (let entry in entries) {
		let range = split(entry, '~');
		if (day >= range[0] && day <= (range[1] ?? range[0]))
			return true;
	}
	return false;
}

function resume_time(cfg) {
	let value = cfg.resume_time;
	return value && valid_time(value) && value < '23:30' ? value : '06:30';
}

// The whole night belongs to the date on which the network would resume.
// timelocal normalizes month/year changes before weekday and holiday checks.
function night_until(cfg, epoch) {
	if (cfg.night_pause == '0')
		return 0;
	let d = localtime(epoch);
	let hm = sprintf('%02d:%02d', d.hour, d.min);
	let resume = resume_time(cfg);
	if (hm >= '23:30')
		d.mday++;
	else if (hm >= resume)
		return 0;
	d.hour = int(substr(resume, 0, 2), 10);
	d.min = int(substr(resume, 3), 10);
	d.sec = 0;
	let until = timelocal(d);
	let morning = localtime(until);
	if (morning.wday >= 6)
		return 0;
	let day = calendar_date(morning);
	if (holiday(day, HOLIDAYS) || holiday(day, split(cfg.extra_holidays || '', ' ')))
		return 0;
	return until;
}

function active(cfg, now) {
	let any = false;
	for (let i = 0; i < 7; i++)
		any ||= cfg['day_' + i] == '1';
	if (any && cfg['day_' + (now.wday % 7)] != '1')
		return false;
	let start = cfg.active_start, end = cfg.active_end;
	if (!start || !end || start == end)
		return true;
	let hm = sprintf('%02d:%02d', now.hour, now.min);
	return start < end ? hm >= start && hm < end : hm >= start || hm < end;
}

export { DIR, DEADLINE, MAX_INTERVAL, acquire, save_file, deadline, interval, jitter, rand_range,
	valid_time, active, normalize_holidays, resume_time, night_until };
