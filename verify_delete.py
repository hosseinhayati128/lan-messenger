"""Deletion uses synthetic chats only; no running messenger data is accessed."""
import io
import pathlib
import tempfile
from unittest.mock import patch
from lan_messenger import Store

folder=pathlib.Path(tempfile.mkdtemp(prefix='qa-delete-'))
store=Store(folder/'history.sqlite3')
a,ta=store.identity('', '192.168.128.10','Windows')
b,tb=store.identity('', '192.168.128.11','Linux')
c,_=store.identity('', '192.168.128.12','Android Mobile')
def ids(owner,peer):return [row['id'] for row in store.history(owner,peer)['messages']]
first=store.send(a,b,'Keep this')
second=store.send(a,b,'Hide from recipient')
store.delete_message(b,second,'me')
assert ids(a,b)==[first,second]
assert ids(b,a)==[first]
contact=next(item for item in store.state(b)['devices'] if item['id']==a)
assert contact['preview']=='Keep this' and contact['unread']==1
assert store.state(a)['history_revision']==0
assert store.state(b)['history_revision']>0
# Either participant can delete for both, including a previously hidden message.
store.delete_message(b,second,'both')
assert ids(a,b)==[first] and ids(b,a)==[first]
with store.connect() as db:assert not db.execute('SELECT 1 FROM messages WHERE id=?',(second,)).fetchone()
for actor,identifier,scope in ((c,first,'both'),(a,first,'invalid'),(a,True,'both'),(a,0,'me')):
 try:store.delete_message(actor,identifier,scope)
 except ValueError:pass
 else:raise AssertionError('Invalid or unrelated delete was allowed')
assert ids(a,b)==[first]
file=store.attach(a,b,'photo.png',4,io.BytesIO(b'photo'[:4]))
path=store.attachment(a,file)['path']
store.delete_message(a,file,'me')
assert store.attachment(a,file) is None
assert store.attachment(b,file)['path']==path and path.exists()
store.delete_message(b,file,'both')
assert not path.exists() and store.attachment(b,file) is None
# If storage is temporarily unavailable, metadata/access disappear immediately,
# while cleanup is durable and retried when the server is restarted.
file=store.attach(a,b,'blocked.bin',3,io.BytesIO(b'abc'))
path=store.attachment(a,file)['path']
original=pathlib.Path.unlink
def refuse(target,*args,**kwargs):
 if target==path:raise PermissionError('Test storage failure')
 return original(target,*args,**kwargs)
with patch.object(pathlib.Path,'unlink',refuse):store.delete_message(a,file,'both')
assert file not in ids(a,b) and store.attachment(b,file) is None and path.exists()
store=Store(folder/'history.sqlite3')
assert not path.exists() and ids(a,b)==[first]
# Hidden messages must remain hidden after restart and an IP change.
store.delete_message(a,first,'me')
store=Store(folder/'history.sqlite3')
assert ids(a,b)==[] and ids(b,a)==[first]
assert store.identity(ta, '192.168.128.11','Windows')[0]==a
assert ids(a,b)==[] and ids(b,a)==[first]
self_message=store.send(b,b,'Saved note')
store.delete_message(b,self_message,'both')
assert not store.history(b,b)['messages']
store.moving_to='http://new-host/'
try:store.delete_message(b,first,'both')
except ValueError:pass
else:raise AssertionError('Deletion bypassed migration pause')
print('PASS: deletion scopes, either-participant permissions, unread/previews, attachment access and cleanup, cleanup retries, restart, IP change, saved messages, and migration pause.')
