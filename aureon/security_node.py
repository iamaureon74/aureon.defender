"""Read-only Linux/Pi USB baseline and security-service observations.

No installers, USB blocking, firewall changes or baseline writes occur implicitly.
USB descriptors are spoofable; a baseline difference is not proof of an attack.
"""
import argparse
import hashlib
import hmac
import ipaddress
import json
import socket
import threading
import time
import urllib.parse
import urllib.request
import platform
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

SERVICES = ("usbguard", "crowdsec", "suricata", "auditd", "clamav-daemon", "pihole-FTL")
TOOLS = ("usbguard", "aide", "lynis", "cscli", "suricata", "zeek", "clamscan", "osqueryi", "exiftool", "pihole")


MAX_REPORT = 1_000_000
SIG_HEADER = 'X-Aureon-Signature'


def sign(body, key):
    """HMAC-SHA256 of the report bytes with the key shared by the Node and the PC."""
    return hmac.new(key.encode('utf-8'), body, hashlib.sha256).hexdigest()


def load_report(path):
    """Read the report on the PC: copied by hand, or fetched from the Node by the engine (then provenance says so)."""
    data = validate(json.loads(Path(path).read_text(encoding='utf-8')))
    kept = data.get('provenance_fetched')
    data['provenance'] = kept if isinstance(kept, str) and kept.startswith('fetched from ') \
        else 'operator-imported; not authenticated attestation'
    return data


def validate(data):
    if not isinstance(data, dict) or data.get('version') != 1 or data.get('mode') != 'read_only':
        raise ValueError('unsupported security-node report')
    t = datetime.fromisoformat(data['generated_at'].replace('Z', '+00:00'))
    if t.tzinfo is None:
        raise ValueError('report timestamp requires timezone')
    age = (datetime.now(timezone.utc)-t).total_seconds()
    data['stale'] = age > 300 or age < -60
    if not isinstance(data.get('findings'), list) or any(not isinstance(f, dict) or not isinstance(f.get('text'), str) for f in data['findings']):
        raise ValueError('invalid report findings')
    return data


def lan_only(url):
    """The PC only asks the Node on this network: an http(s) address whose name resolves to private or loopback IPs."""
    u = urllib.parse.urlparse(url)
    if u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password:
        raise ValueError('node address must be http(s)://host:port/report.json')
    try:
        addrs = {a[4][0] for a in socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == 'https' else 80))}
    except OSError as ex:
        raise ValueError(f'node not found on this network: {u.hostname}') from ex
    for a in addrs:
        ip = ipaddress.ip_address(a.split('%')[0])
        if not (ip.is_private or ip.is_loopback or ip.is_link_local):
            raise ValueError(f'{u.hostname} is not on this network ({ip}); the node report is only fetched over the LAN')
    return u


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        raise ValueError('the node answered with a redirect: ignored, the report must come from the address you linked')


_LAN_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def fetch_report(url, key=None, timeout=5, opener=None):
    """Ask the Node for its report. With a shared key, a report without the right signature is refused."""
    u = lan_only(url)
    req = urllib.request.Request(url, headers={'User-Agent': 'aureon.defender'})
    # straight to the Node: never through a system proxy, and no redirect may send the PC off this network
    with (opener or _LAN_OPENER.open)(req, timeout=timeout) as r:
        body = r.read(MAX_REPORT + 1)
        sig = r.headers.get(SIG_HEADER, '')
    if len(body) > MAX_REPORT:
        raise ValueError('node report is too large')
    if key:
        if not sig or not hmac.compare_digest(sig, sign(body, key)):
            raise ValueError('node report signature does not match the shared key: ignored')
    data = validate(json.loads(body.decode('utf-8')))
    data['provenance_fetched'] = f"fetched from {u.hostname} · " + (
        'signed with the shared key' if key else 'unsigned: set the same key on the node and the pc to check it')
    data['fetched_at'] = time.time()
    return data


def serve(host='0.0.0.0', port=8765, every=60, key=None, baseline=None, ready=None):
    """On the Node: serve GET /report.json, refreshed every `every` seconds. Read-only; nothing else is served."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    cache = {'t': 0, 'body': b''}
    lock = threading.Lock()

    def body():
        with lock:
            if time.time() - cache['t'] >= every:
                cache['body'] = json.dumps(collect(baseline)).encode('utf-8')
                cache['t'] = time.time()
            return cache['body']

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if urllib.parse.urlparse(self.path).path != '/report.json':
                self.send_response(404)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            data = body()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            if key:
                self.send_header(SIG_HEADER, sign(data, key))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer((host, port), H)
    if ready:
        ready(srv)
    srv.serve_forever()


def usb_inventory(root=Path('/sys/bus/usb/devices')):
    result = []
    if not root.is_dir():
        return None
    for device in sorted(root.iterdir()):
        if not (device / 'idVendor').is_file():
            continue  # skip interface entries
        values = {}
        try:
            for key in ('idVendor', 'idProduct', 'bDeviceClass', 'manufacturer', 'product', 'serial', 'authorized'):
                p = device / key
                values[key] = p.read_text(encoding='utf-8', errors='replace').strip() if p.is_file() else ''
        except OSError:
            result.append(dict(port=device.name, status='read_failed'))
            continue
        # Do not export serials or manufacturer-provided text by default.
        identity = {k: values[k] for k in ('idVendor', 'idProduct', 'bDeviceClass', 'serial')}
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        result.append(dict(port=device.name, vendor=values['idVendor'], product=values['idProduct'],
                           device_class=values['bDeviceClass'], fingerprint=digest,
                           authorized=values['authorized'] == '1' if values['authorized'] in ('0', '1') else None,
                           status='observed'))
    return result


def service_status(name):
    tool = shutil.which('systemctl')
    if not tool:
        return 'unknown'
    try:
        r = subprocess.run([tool, 'is-active', name + '.service'], capture_output=True,
                           text=True, timeout=4)
    except (OSError, subprocess.TimeoutExpired):
        return 'collection_failed'
    value = r.stdout.strip()
    return value if value in ('active', 'inactive', 'failed', 'activating', 'deactivating') else 'unknown'


def compare(current, baseline):
    def keys(rows):
        if not isinstance(rows, list) or any(not isinstance(r, dict) or not isinstance(r.get('port'), str)
                                            or not isinstance(r.get('fingerprint'), str) for r in rows):
            raise ValueError('baseline/current USB records require port and fingerprint')
        return {(r['port'], r['fingerprint']) for r in rows}
    before, after = keys(baseline), keys(current)
    return dict(added=[dict(port=p, fingerprint=f) for p, f in sorted(after-before)],
                removed=[dict(port=p, fingerprint=f) for p, f in sorted(before-after)])


def collect(baseline=None, root=Path('/sys/bus/usb/devices')):
    linux = platform.system() == 'Linux'
    usb = usb_inventory(root) if linux else None
    services = {s: service_status(s) for s in SERVICES} if linux else {}
    findings = []
    changes = None
    if baseline is not None and usb is not None:
        if any(r.get('status') != 'observed' for r in usb):
            findings.append(dict(level='low', text='USB reads failed; baseline comparison skipped.'))
        else:
            changes = compare(usb, baseline)
            if changes['added'] or changes['removed']:
                findings.append(dict(level='medium', text='USB baseline differs. Review expected replacements, moves and reconnects before treating this as suspicious.'))
    for name, state in services.items():
        if state != 'active':
            findings.append(dict(level='low', text=f'{name} service state: {state}. Coverage is unverified; check whether this service is intended on this node.'))
    return dict(version=1, generated_at=datetime.now(timezone.utc).isoformat(),
                platform=platform.system(), machine=platform.machine(), mode='read_only',
                usb_status='observed' if usb is not None else 'unavailable', usb=usb,
                tools={t: bool(shutil.which(t)) for t in TOOLS} if linux else {},
                services=services, changes=changes, findings=findings,
                limits=['Service active does not verify rules, traffic visibility or enforcement.',
                        'USB descriptors and serial hashes are spoofable, and identify neither a person nor intent.',
                        'A Pi monitors its own USB bus; it does not inspect laptop USB ports remotely.',
                        'Moving devices between ports changes the comparison; no baseline is trusted automatically.'])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--baseline', help='Earlier security-node JSON report explicitly trusted by the operator')
    p.add_argument('--out')
    p.add_argument('--serve', metavar='HOST:PORT', help='serve /report.json on this address for the PC to fetch (read-only)')
    p.add_argument('--every', type=int, default=60, help='with --serve: seconds between fresh reports')
    p.add_argument('--key-file', help='with --serve: file holding the key shared with the PC; reports are signed with it')
    a = p.parse_args(argv)
    try:
        baseline = None
        if a.baseline:
            old = json.loads(Path(a.baseline).read_text(encoding='utf-8'))
            if old.get('version') != 1 or old.get('usb_status') != 'observed':
                raise ValueError('baseline requires version 1 and observed USB data')
            baseline = old['usb']
            compare([], baseline)  # validate even if current host is not Linux
        if a.serve:
            host, _, port = a.serve.rpartition(':')
            key = Path(a.key_file).read_text(encoding='utf-8').strip() if a.key_file else None
            print(f'serving the node report on http://{host or "0.0.0.0"}:{port}/report.json every {a.every}s'
                  + (' (signed)' if key else ' (unsigned: add --key-file to sign it)'))
            serve(host or '0.0.0.0', int(port), max(10, a.every), key, baseline)
            return 0
        report = json.dumps(collect(baseline), indent=2)
        if a.out:
            Path(a.out).write_text(report+'\n', encoding='utf-8')
        else:
            print(report)
    except (OSError, ValueError, KeyError, TypeError) as ex:
        p.error(str(ex))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
