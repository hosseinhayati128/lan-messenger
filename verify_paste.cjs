// Clipboard regression tests use synthetic files and no live chat data.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const {parseHTML}=require('linkedom');
const html=fs.readFileSync(require('node:path').join(__dirname,'messenger.html'),'utf8');
const {document,window}=parseHTML(html);
Object.defineProperty(document.getElementById('theme'),'value',{value:'system',writable:true});
window.HTMLElement.prototype.focus=function(){};
const context=vm.createContext({document,window,File,Intl,Map,Set,Array,Boolean,String,Number,Math,Date,URL,console,fetch:()=>new Promise(()=>{}),setInterval:()=>{},setTimeout:()=>{},clearTimeout:()=>{}});
for(const script of html.matchAll(/<script>([\s\S]*?)<\/script>/g))vm.runInContext(script[1],context);
const run=code=>vm.runInContext(code,context),compose=document.getElementById('compose');
function paste(files=[],items=[],text=''){const event=new window.Event('paste',{bubbles:true,cancelable:true});event.clipboardData={files,items,getData:()=>text};compose.dispatchEvent(event);return event;}
const image=new File(['screenshot bytes'],'screenshot.png',{type:'image/png'});
run("peer='alice'");compose.value='Keep my caption';
assert.equal(paste([image],[{kind:'file',type:image.type,getAsFile:()=>image}]).defaultPrevented,true);
assert.equal(run("fileDrafts.get('alice').length"),1,'A clipboard image must become one unsent attachment');
assert.equal(run("fileDrafts.get('alice')[0].size"),image.size);
assert.equal(compose.value,'Keep my caption');
assert.equal(paste([],[],'plain text').defaultPrevented,false);
assert.equal(paste([image],[],'caption').defaultPrevented,false,'Mixed clipboard text must retain native paste');
assert.equal(run("fileDrafts.get('alice').length"),2);
run("peer='bob'");
const unnamed=new File(['image'],'',{type:'image/jpeg'});
paste([],[{kind:'file',type:'image/jpeg',getAsFile:()=>unnamed},{kind:'file',type:'image/png',getAsFile:()=>null}]);
assert.match(run("fileDrafts.get('bob')[0].name"),/\.jpg$/);
assert.equal(run("fileDrafts.get('alice').length"),2);
document.querySelector('#pending-files button').onclick();
assert.equal(run("fileDrafts.get('bob').length"),0);
for(const state of ['busy=true','busy=false;moving=true','moving=false;peer=null']){run(state);paste([image]);assert.equal(run("fileDrafts.get('bob').length"),0);}
run("peer='bob'");paste([new File(['text'],'notes.txt',{type:'text/plain'})]);
assert.equal(run("fileDrafts.get('bob').length"),0);
console.log('PASS: clipboard images, item fallback, filenames, ordinary/mixed text, removal, conversation isolation, and upload guards.');
