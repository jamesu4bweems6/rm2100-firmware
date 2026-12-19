'use strict';

import { readfile, unlink, stat } from 'fs';
import { cursor } from 'uci';
import { DIR, DEADLINE, MAX_INTERVAL, acquire, save_file, deadline, interval, jitter, rand_range,
	active, night_until, resume_time } from './control.uc';
import { authenticate } from './portal.uc';
import { clear_session, request, check_online } from './http.uc';

const JOB = DIR + '/job';
const HOLD = DIR + '/hold';
const SESSION_TTL_MIN = 45 * 60;
const SESSION_TTL_MAX = 75 * 60;
let retry = 0, next = 0, until = deadline();
let held = !!stat(HOLD);
let online_until = 0;

function wait_ms(ms) {
	sleep(ms);
}

function schedule_delay(cfg, seconds) {
	// A long interval, failed probe or manual check must not skip a boundary.
	if (cfg.night_pause != '0') {
		let now = time(), d = localtime(now);
		let cutoff = (23 * 60 + 30 - d.hour * 60 - d.min) * 60 - d.sec;
		if (cutoff > 0 && cutoff < seconds)
			return cutoff;
		if (night_until(cfg, now))
			return 1;
	}
	return seconds;
}

function record(info) {
	info.updated = time();
	info.held = held;
	save_file(DIR + '/status', sprintf('%J', info));
}

// Return the local recheck delay, or zero while automatic requests are allowed.
function schedule_pause(cfg) {
	let now = time(), end = night_until(cfg, now);
	if (!end && active(cfg, localtime(now)))
		return 0;
	retry = 0;
	if (!end) {
		record({ state: 'scheduled' });
		return 30;
	}
	record({ state: 'night_pause', until: end, resume: resume_time(cfg) });
	// Re-evaluate locally after a time correction without sending a probe.
	let left = end - now;
	return left > 30 ? 30 : (left > 0 ? left : 1);
}

function run(job) {
	let cfg = cursor().get_all('campusauth', 'login') || {};
	let delay = interval(cfg.interval);
	let automatic = !job || job == 'apply';
	let paused = 0;
	function allowed() {
		if (automatic && !paused)
			paused = schedule_pause(cfg);
		return !paused;
	}

	// Only a portal response may extend the deadline. Invalidate on all other
	// outcomes, including a skipped cycle, a changed account or a failed request.
	let cached_until = online_until;
	online_until = 0;
	if (job == 'apply' || job == 'login') {
		held = false;
		unlink(HOLD);
		retry = 0;
	}

	if (until > time()) {
		record({ state: 'cooldown', until: until });
		return 30;
	}
	if (until) {
		unlink(DEADLINE);
		unlink(DIR + '/until');
		unlink('/tmp/campus-auth.banuntil');
		until = 0;
	}
	if (automatic) {
		if (held)
			return 60;
		if (cfg.enabled != '1') {
			record({ state: 'disabled' });
			return 0;
		}
		if (!allowed())
			return paused;
		if (!cfg.username || !cfg.password) {
			record({ state: 'missing' });
			return jitter(delay);
		}
		if (!job && clock(true)[0] < cached_until && check_online()) {
			if (!allowed())
				return paused;
			if (clock(true)[0] < cached_until) {
				online_until = cached_until;
				retry = 0;
				record({ state: 'online' });
				return schedule_delay(cfg, jitter(delay));
			}
		}
	}

	let action = automatic ? 'login' : job;
	record({ state: 'checking' });
	clear_session();
	// A request or a pause can cross a night, time-of-day or weekday boundary.
	let info = authenticate(action, cfg, function(url, ref, mode, post) {
		return allowed() ? request(url, ref, mode, post) : null;
	}, function(min_ms, max_ms) {
		let left = rand_range(min_ms, max_ms);
		while (left > 0) {
			if (!allowed())
				return false;
			let step = left > 500 ? 500 : left;
			wait_ms(step);
			left -= step;
		}
		return allowed();
	});
	clear_session();
	if (paused)
		return paused;

	if (info.state == 'online')
		online_until = clock(true)[0] + rand_range(SESSION_TTL_MIN, SESSION_TTL_MAX);
	if (info.state == 'cooldown') {
		until = time() + info.wait;
		info.until = until;
		if (!save_file(DEADLINE, '' + until))
			save_file(DIR + '/until', '' + until);
		delay = 30;
	}
	else if ((action == 'logout' && info.state == 'offline') ||
	         match(info.state, /^(binding|rejected|interactive)$/)) {
		// A successful logout or a definitive denial requires an explicit
		// login or settings change before another password is submitted.
		held = true;
		save_file(HOLD, '1');
	}
	else if (match(info.state, /^(unreachable|page_failed|bad_config|bad_reply|unexpected|maintenance|not_desktop)$/)) {
		retry = retry ? retry * 2 : delay;
		if (retry > MAX_INTERVAL)
			retry = MAX_INTERVAL;
		delay = retry;
	}
	else {
		retry = 0;
	}

	record(info);
	if (cfg.enabled != '1' || held)
		return 0;
	if (info.state == 'cooldown')
		return delay;
	return schedule_delay(cfg, jitter(delay));
}

// Network operations never block rpcd. The disabled worker sleeps until a
// manual command arrives. Keep the next scheduled check on a monotonic clock.
function tick() {
	if (!stat(JOB) && (next == null || clock(true)[0] < next))
		return;
	let lock = acquire();
	if (!lock)
		return;
	let job = readfile(JOB, 16);
	unlink(JOB);
	let delay;
	try {
		delay = run(job);
	} catch (e) {
		clear_session();
		record({ state: 'error' });
		delay = 90;
	}
	next = delay ? clock(true)[0] + delay : null;
	lock.close();
}

while (true) {
	tick();
	sleep(2000);
}
