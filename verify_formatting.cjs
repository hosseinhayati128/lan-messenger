// Run with Node.js and linkedom. Uses the real page script with an isolated DOM.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const {parseHTML}=require('linkedom');
const html=fs.readFileSync(require('node:path').join(__dirname,'messenger.html'),'utf8');
const {document,window}=parseHTML(html);
// LinkeDOM's select value is read-only; browsers provide a writable property.
Object.defineProperty(document.getElementById('theme'),'value',{value:'system',writable:true});
window.HTMLElement.prototype.focus=function(){};
window.HTMLElement.prototype.setSelectionRange=function(start,end){this.selectionStart=start;this.selectionEnd=end;};
window.HTMLElement.prototype.setRangeText=function(text,start,end){this.value=this.value.slice(0,start)+text+this.value.slice(end);};
const context=vm.createContext({document,window,Event:window.Event,Intl,Map,Set,Array,Boolean,String,Number,Math,Date,URL,console,
  fetch:()=>new Promise(()=>{}),setInterval:()=>{},setTimeout:()=>{},clearTimeout:()=>{}});
for(const script of html.matchAll(/<script>([\s\S]*?)<\/script>/g))vm.runInContext(script[1],context);
const run=code=>vm.runInContext(code,context);
const el=id=>document.getElementById(id);
function show(text){context.sample=text;run("me={id:'me'};newest=[{id:1,sender:'me',body:sample,sent:1}];older=[];renderMessages(true)");return document.querySelector('.body');}
// Catches plain-text-only rendering and accidental interpretation of code/HTML.
let body=show('**Bold** __Italic__ *also italic* ~~Old~~ <u>Underlined</u>');
assert.equal(body.querySelector('strong')?.textContent,'Bold');
assert.equal(body.querySelector('em')?.textContent,'Italic');
assert.equal(body.querySelectorAll('em').length,2);
assert.equal(body.querySelector('s')?.textContent,'Old');
assert.equal(body.querySelector('u')?.textContent,'Underlined');
body=show('**bold and __nested italic__**');
assert.equal(body.querySelector('strong em')?.textContent,'nested italic');
body=show('`<img src=x onerror=alert(1)> **literal**`');
assert.equal(body.querySelector('code')?.textContent,'<img src=x onerror=alert(1)> **literal**');
assert.equal(body.querySelector('strong'),null);
assert.equal(body.querySelector('img'),null);
body=show('Before\n```python\n  print("<script>")\n\n  # **literal**\n```\nAfter');
assert.equal(body.querySelector('pre code')?.textContent,'  print("<script>")\n\n  # **literal**');
context.copied=null;run('copy=value=>{copied=value}');
body.querySelector('.copy-code').click();
assert.equal(context.copied,'  print("<script>")\n\n  # **literal**');
body=show('"""\nQuoted **words**\nSecond line\n"""');
assert.equal(body.querySelector('blockquote strong')?.textContent,'words');
assert(body.querySelector('blockquote').textContent.includes('Second line'));
body=show('||hidden **secret**||');
const spoiler=body.querySelector('.spoiler');assert(spoiler);
assert.equal(spoiler.getAttribute('aria-pressed'),'false');spoiler.click();
assert.equal(spoiler.getAttribute('aria-pressed'),'true');
body=show('<script>alert(1)</script> <img src=x onerror=alert(1)>');
assert.equal(body.querySelector('script,img'),null);
assert.equal(body.textContent,'<script>alert(1)</script> <img src=x onerror=alert(1)>');
assert.equal(show('**unfinished').textContent,'**unfinished');
const unmatched='<u>'.repeat(60000);assert.equal(show(unmatched).textContent,unmatched);

assert.equal(show('\\**literal\\**').querySelector('strong'),null);
// Conversation previews must not leak spoiler text, including truncated previews.
run("devices=[{id:'other',name:'Other',ip:'127.0.0.2',preview:'**Notes** ||private truncated'}];renderContacts()");
assert.equal(document.querySelector('.contact .preview').textContent,'Notes [Spoiler]');
// Controls insert Telegram-style delimiters, toggle them, and update saved drafts.
run("peer='alice'");
const compose=el('compose');compose.value='hello';compose.setSelectionRange(0,5);
el('format-bold').click();assert.equal(compose.value,'**hello**');
assert.equal(run("drafts.get('alice')"),'**hello**');
el('format-bold').click();assert.equal(compose.value,'hello');
for(const [key,shift,want] of [['i',false,'__hello__'],['u',false,'<u>hello</u>'],['x',true,'~~hello~~'],['m',true,'`hello`']]){
 compose.value='hello';compose.setSelectionRange(0,5);
 const event=new window.Event('keydown',{bubbles:true,cancelable:true});Object.assign(event,{key,ctrlKey:true,shiftKey:shift});
 compose.dispatchEvent(event);assert.equal(compose.value,want);assert.equal(event.defaultPrevented,true);
}
compose.value='line one\nline two';compose.setSelectionRange(0,compose.value.length);
const mono=new window.Event('keydown',{bubbles:true,cancelable:true});Object.assign(mono,{key:'M',ctrlKey:true,shiftKey:true});compose.dispatchEvent(mono);
assert.equal(compose.value,'```\nline one\nline two\n```');
assert.equal(show(compose.value).querySelector('pre code').textContent,'line one\nline two');
compose.value='hello';compose.setSelectionRange(0,5);el('format-quote').click();
assert.equal(show(compose.value).querySelector('blockquote')?.textContent,'hello');
compose.value='';compose.setSelectionRange(0,0);el('format-code').click();
assert.equal(compose.value,'``');assert.equal(compose.selectionStart,1);
run('moving=true;renderFiles()');assert.equal(el('format-bold').disabled,true);
console.log('PASS: Telegram formatting, nested emphasis, code spacing/copy, quotes, spoilers, literal HTML, incomplete markers, toolbar toggles, shortcuts, and draft persistence.');
