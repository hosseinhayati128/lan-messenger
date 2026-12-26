"""Synthetic tests for clearer defaults and preservation of manually chosen names."""
import pathlib
import tempfile
import time
from lan_messenger import Store

folder=pathlib.Path(tempfile.mkdtemp(prefix='qa-names-'))
store=Store(folder/'history.sqlite3')
identifier,token=store.identity('', '192.168.128.52', 'Windows NT 10.0')
assert store.state(identifier)['me']['name']=='Windows PC · 52'
phone,_=store.identity('', '192.168.128.61', 'Android 13; Mobile')
tablet,_=store.identity('', '192.168.128.62', 'Android 13; SM-P610')
assert store.state(phone)['me']['name']=='Android phone · 61'
assert store.state(tablet)['me']['name']=='Android tablet · 62'
ipad,_=store.identity('', '192.168.128.63', 'iPad; CPU OS')
assert store.state(ipad)['me']['name']=='iPad · 63'
# A resolved name replaces an automatic default, including an offline contact.
resolved={}
store=Store(folder/'history.sqlite3',name_lookup=resolved.get)
resolved['192.168.128.52']='Hosseins-Laptop'
assert store.state(phone)['devices'][0]['name'] # contacts are still intact
assert store.state(identifier)['me']['name']=='Hosseins-Laptop'
# Explicitly saving even the current automatic name makes it manual.
store.rename(identifier,'Hosseins-Laptop')
resolved['192.168.128.52']='Different-PC'
assert store.state(identifier)['me']['name']=='Hosseins-Laptop'
store=Store(folder/'history.sqlite3',name_lookup=resolved.get)
store.identity(token,'192.168.128.80','Windows')
assert store.state(identifier)['me']['name']=='Hosseins-Laptop'
# Default addresses update on a move, without creating a second device.
other,other_token=store.identity('', '192.168.128.90','Windows')
assert store.identity(other_token,'192.168.128.91','Windows')[0]==other
assert store.state(other)['me']['name']=='Windows PC · 91'
# Old generic labels are upgraded; old personal labels are preserved.
with store.connect() as db:
 db.execute("INSERT INTO devices VALUES(?,?,?,?,?,?)",('legacy-default','Ubuntu / Linux',None,'192.168.128.92',1,0))
 db.execute("INSERT INTO devices VALUES(?,?,?,?,?,?)",('legacy-person','Sara Ahmadi',None,'192.168.128.93',2,0))
store=Store(folder/'history.sqlite3',name_lookup=resolved.get)
assert store.state('legacy-default')['me']['name']=='Linux PC · 92'
assert store.state('legacy-person')['me']['name']=='Sara Ahmadi'
# An explicitly saved generic label stays manual after restart.
store.rename('legacy-person','Windows PC')
assert Store(folder/'history.sqlite3',name_lookup=resolved.get).state('legacy-person')['me']['name']=='Windows PC'
print('PASS: distinct device defaults, discovered hostnames, offline contacts, manual overrides, restart persistence, IP changes, and legacy upgrades.')

# A DNS failure never blocks identity requests or floods the resolver with retries.
import socket
import threading
from lan_platform import NetworkNames, clean_hostname
assert clean_hostname('Office-PC.local.')=='Office-PC'
assert clean_hostname('localhost.localdomain') is None
assert clean_hostname('192.168.128.52') is None
assert clean_hostname('<script>bad</script>') is None
release=threading.Event()
started=threading.Event()
lookup_calls=[]
lookup_lock=threading.Lock()
def blocked_lookup(ip):
    with lookup_lock:
        lookup_calls.append(ip)
        if len(lookup_calls)==4:started.set()
    release.wait(2)
    return ('Office-PC.local',[],[ip])
resolver=NetworkNames('192.168.128.1',lookup=blocked_lookup)
began=time.monotonic()
for number in range(10,18):assert resolver.get('192.168.128.'+str(number)) is None
assert time.monotonic()-began<1
assert started.wait(1)
assert len(lookup_calls)==4
release.set()
for _ in range(100):
    if resolver.get('192.168.128.10')=='Office-PC':break
    time.sleep(.01)
else:raise AssertionError('Background hostname did not become available')
for _ in range(10):assert resolver.get('192.168.128.10')=='Office-PC'
assert lookup_calls.count('192.168.128.10')==1
fail_calls=[]
def failed_lookup(ip):
    fail_calls.append(ip)
    raise socket.herror('No LAN name')
failed=NetworkNames('192.168.128.1',lookup=failed_lookup)
assert failed.get('192.168.128.20') is None
for _ in range(20):
    time.sleep(.005)
    assert failed.get('192.168.128.20') is None
assert len(fail_calls)==1
print('PASS: safe hostname normalization, bounded background lookups, nonblocking fallback, cached results, and cached DNS failures.')

# Reset must discard the manual label and re-enable future discovery.
reset_store=Store(folder/'reset.sqlite3',name_lookup=resolved.get)
reset_id,_=reset_store.identity('', '192.168.128.140','Windows')
reset_store.rename(reset_id,'Chosen Person')
reset_store.reset_name(reset_id,'Windows')
assert reset_store.state(reset_id)['me']['name']=='Windows PC · 140'
resolved['192.168.128.140']='Discovered-Laptop'
assert reset_store.state(reset_id)['me']['name']=='Discovered-Laptop'
reset_store.rename(reset_id,'Another Person')
reset_store.reset_name(reset_id,'Windows')
assert reset_store.state(reset_id)['me']['name']=='Discovered-Laptop'
reset_store=Store(folder/'reset.sqlite3',name_lookup=resolved.get)
resolved['192.168.128.140']='Updated-Laptop'
assert reset_store.state(reset_id)['me']['name']=='Updated-Laptop'
reset_store.moving_to='http://new-host/'
try:reset_store.reset_name(reset_id,'Windows')
except ValueError:pass
else:raise AssertionError('Reset must honor a paused migration')
print('PASS: reset restores fallback or hostname, enables future discovery, survives restart, and honors migration pause.')
