"""Native ucode smoke test; UCODE_BIN selects the matching firmware interpreter.

Replace only fs/uci I/O with stubs. All syntax, builtins and RPC logic run in
ucode itself, so a JavaScript shim cannot hide an unsupported builtin.
"""
import os
from pathlib import Path
import re
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
stub = r'''
function readfile(path) {
    if (path == '/proc/sys/kernel/random/uuid')
        return 'a1b2c3d4-e5f6-4718-893a-4b5c6d7e8f90';
    return null;
}
function cursor() { return null; }
function popen(cmd) { return null; }
'''

checks = {
    '95-campus-mac-luci': r'''
let mac = plugin.campusmac.rotate.call({}, {}).mac;
assert(match(mac, /^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/), 'invalid MAC format');
assert((int(substr(mac, 0, 2), 16) & 3) == 0, 'MAC must remain globally administered unicast');
assert(mac == '3c:fd:fe:a1:b2:c3', 'wrong OUI selection or hex conversion');
''',
}

with tempfile.TemporaryDirectory(prefix='campus-native-') as temp:
    for filename, checks_code in checks.items():
        src = (root / 'files/etc/uci-defaults' / filename).read_text(encoding='utf-8')
        uc = re.search(r"<<'UCEOF'\n(.*?)\nUCEOF", src, re.S)[1]
        uc = re.sub(r'^import .*?;', '', uc, flags=re.M)
        script = Path(temp) / (filename + '.uc')
        script.write_text(stub + '\nlet plugin = (function() {\n' + uc + '\n})();\n' + checks_code,
                          encoding='utf-8', newline='\n')
        subprocess.run([os.environ.get('UCODE_BIN', 'ucode'), str(script)], check=True)
        print(filename + ': native ucode PASS')

subprocess.run([os.environ.get('UCODE_BIN', 'ucode'), str(root / 'tests/campus_portal.uc')], check=True)
