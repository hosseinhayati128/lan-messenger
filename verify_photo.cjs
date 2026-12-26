// DOM-level regression checks. Install linkedom to run; no live chat data is used.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const {parseHTML}=require('linkedom');
const html=fs.readFileSync(require('node:path').join(__dirname,'messenger.html'),'utf8');
const {document,window}=parseHTML(html);
// LinkeDOM's select value is read-only; browsers provide a writable property.
Object.defineProperty(document.getElementById('theme'),'value',{value:'system',writable:true});
let clicked=null;
window.HTMLElement.prototype.focus=function(){document.testFocus=this.id;};
window.HTMLElement.prototype.click=function(){clicked=this.id;this.dispatchEvent(new window.Event('click',{bubbles:true}));};
const context=vm.createContext({document,window,Intl,Map,Set,Array,Boolean,String,Number,Math,Date,URL,console,
  fetch:()=>new Promise(()=>{}),setInterval:()=>{},setTimeout:()=>{},clearTimeout:()=>{}});
for(const script of html.matchAll(/<script>([\s\S]*?)<\/script>/g))vm.runInContext(script[1],context);
const run=code=>vm.runInContext(code,context);
const el=id=>document.getElementById(id);
run("peer='alice'");
el('attach').click();
assert(el('take-photo'),'Attach files must offer Take photo');
assert.equal(el('attachment-options').hidden,false);
assert.equal(el('attach').getAttribute('aria-expanded'),'true');
el('take-photo').click();
assert.equal(clicked,'photo-input');
assert.equal(el('photo-input').getAttribute('accept'),'image/*');
assert.equal(el('photo-input').getAttribute('capture'),'environment');
assert.equal(el('attachment-options').hidden,true);
const photo={name:'camera-photo.jpg',size:1234,type:'image/jpeg'};
el('photo-input').files=[photo];el('photo-input').onchange();
assert.equal(el('pending-files').children.length,1);
assert.equal(el('photo-input').value,'');
// A picker opened in one conversation must not attach to a newly selected peer.
el('attach').click();el('take-photo').click();
run("peer='bob'");
el('photo-input').files=[{...photo,name:'second-photo.jpg'}];el('photo-input').onchange();
assert.equal(run("(fileDrafts.get('alice')||[]).length"),2);
assert.equal(run("(fileDrafts.get('bob')||[]).length"),0);
assert.equal(el('pending-files').children.length,0);
// Cancelling capture leaves drafts alone.
el('attach').click();el('take-photo').click();
el('photo-input').files=[];el('photo-input').onchange();
assert.equal(run("(fileDrafts.get('bob')||[]).length"),0);
el('attach').click();
const escape=new window.Event('keydown',{bubbles:true});escape.key='Escape';document.dispatchEvent(escape);
assert.equal(el('attachment-options').hidden,true);
assert.equal(document.testFocus,'attach');
el('attach').click();el('choose-files').click();
assert.equal(clicked,'file-input');
assert.equal(el('file-input').hasAttribute('multiple'),true);
el('file-input').files=[{name:'ordinary.txt',size:2}];el('file-input').onchange();
assert.equal(run("fileDrafts.get('bob').length"),1);
run('busy=true;renderFiles()');
assert.equal(el('attach').disabled,true);
assert.equal(el('attachment-options').hidden,true);
console.log('PASS: attachment choices, camera configuration, photo drafts, original-recipient isolation, cancellation, Escape, ordinary files, and busy state.');
