#!/bin/sh
# Run from the extracted add-on on the router. No WAN or firewall restart.
set -eu
[ "$(id -u)" = 0 ] || { echo '请用 root 安装' >&2; exit 1; }
for file in /usr/bin/curl /usr/bin/ucode /usr/lib/ucode/fs.so /usr/lib/ucode/uci.so /usr/lib/rpcd/ucode.so; do
	[ -f "$file" ] || { echo "缺少 $file，请先安装依赖" >&2; exit 1; }
done
src="$(cd "$(dirname "$0")/files" && pwd)"
[ -s "$src/usr/share/campus-portal/worker.uc" ]
[ -s "$src/etc/init.d/campus-portal" ]
[ -s "$src/etc/config/campusauth" ]

if [ -x /etc/init.d/campus-portal ]; then
	/etc/init.d/campus-portal stop
fi
if [ -x /etc/init.d/campus-auth ]; then
	/etc/init.d/campus-auth stop
	/etc/init.d/campus-auth disable
fi

# Keep the local account, schedule and any outstanding server cooldown.
if [ ! -f /etc/config/campusauth ]; then
	(umask 077; cp "$src/etc/config/campusauth" /etc/config/campusauth)
fi
chmod 0600 /etc/config/campusauth
cp -R "$src/usr" "$src/www" /
cp "$src/etc/init.d/campus-portal" /etc/init.d/campus-portal
chmod 0755 /etc/init.d/campus-portal
rm -f /etc/init.d/campus-auth /usr/bin/campus-auth /etc/uci-defaults/93-campus-auth \
	/usr/share/rpcd/ucode/campusauth /usr/share/rpcd/acl.d/campusauth.json \
	/usr/share/luci/menu.d/campusauth.json /usr/share/ucitrack/campusauth.json \
	/www/luci-static/resources/view/campus-portal.js /www/luci-static/resources/view/campus-portal-v2.js \
	/www/luci-static/resources/view/campusauth.js /tmp/campus-auth.status \
	/tmp/campus-auth.params /tmp/campus-auth.cookies
rm -f /tmp/luci-indexcache* /tmp/luci-modulecache/* 2>/dev/null || true
/etc/init.d/campus-portal enable
/etc/init.d/campus-portal start
/etc/init.d/rpcd restart
echo '校园网认证已安装，请重新登录 LuCI，在网络菜单中查看。'
