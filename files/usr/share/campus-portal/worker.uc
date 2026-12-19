'use strict';

import { readfile, unlink, stat } from 'fs';
import { cursor } from 'uci';
import { DIR, DEADLINE, acquire, save_file, deadline, interval, active, night_until, resume_time } from './control.uc';
import { authenticate } from './portal.uc';
import { clear_session, request } from './http.uc';

const JOB = DIR + '/job';
const HOLD = DIR + '/hold';
let retry = 0, next = 0, until = deadline();
let held = !!stat(HOLD);

function record(info) {
	info.updated = time();
	info.held = held;
	save_file(DIR + '/status', sprintf('%J', info));
}

function pause_night(cfg, end) {
	retry = 0;
	record({ state: 'night_pause', until: end, resume: resume_time(cfg) });
	// Re-evaluate locally after a time correction without sending a probe.
	let left = end - time();
	return left > 30 ? 30 : (left > 0 ? left : 1);
}

function run(job) {
	let cfg = cursor().get_all('campusauth', 'login') || {};
	let delay = interval(cfg.interval);
	let automatic = !job || job == 'apply';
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
		let end = night_until(cfg, time());
		if (end)
			return pause_night(cfg, end);
		if (!active(cfg, localtime())) {
			record({ state: 'scheduled' });
			return 30;
		}
		if (!cfg.username || !cfg.password) {
			record({ state: 'missing' });
			return delay;
		}
	}

	let action = automatic ? 'login' : job;
	record({ state: 'checking' });
	clear_session();
	// A request started just before 23:30 may finish after the cutoff.
	let paused = 0;
	let info = authenticate(action, cfg, function(url, ref, xhr, post) {
		if (automatic)
			paused = night_until(cfg, time());
		return paused ? null : request(url, ref, xhr, post);
	});
	clear_session();
	if (paused)
		return pause_night(cfg, paused);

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
		if (retry > 3600)
			retry = 3600;
		delay = retry;
	}
	else {
		retry = 0;
	}

	record(info);
	if (cfg.enabled != '1' || held)
		return 0;
	// A long interval, failed probe or manual check must not skip a boundary.
	if (cfg.night_pause != '0') {
		let now = time(), d = localtime(now);
		let cutoff = (23 * 60 + 30 - d.hour * 60 - d.min) * 60 - d.sec;
		if (cutoff > 0 && cutoff < delay)
			delay = cutoff;
		if (night_until(cfg, now))
			return 1;
	}
	return delay;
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
