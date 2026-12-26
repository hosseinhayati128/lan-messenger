// Theme behavior checks using the actual page scripts and an isolated DOM.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const {parseHTML}=require('linkedom');
const html=fs.readFileSync(require('node:path').join(__dirname,'messenger.html'),'utf8');
function load(saved,systemDark=false,storageFails=false){
 const {window,document}=parseHTML(html);let listener,stored=saved;
 const media={matches:systemDark,addEventListener:(type,fn)=>{listener=fn;}};
 window.matchMedia=()=>media;
 window.localStorage={getItem:()=>{if(storageFails)throw Error('Blocked');return stored;},setItem:(key,value)=>{if(storageFails)throw Error('Blocked');stored=value;}};
 const select=document.getElementById('theme');
 if(select){let value='system';Object.defineProperty(select,'value',{get:()=>value,set:next=>{value=next;}});}
 const context=vm.createContext({window,document,Intl,Map,Set,Array,Boolean,String,Number,Math,Date,URL,console,fetch:()=>new Promise(()=>{}),setInterval:()=>{},setTimeout:()=>{},clearTimeout:()=>{}});
 for(const script of html.matchAll(/<script>([\s\S]*?)<\/script>/g))vm.runInContext(script[1],context);
 return {document,select,stored:()=>stored,changeSystem:dark=>{media.matches=dark;if(listener)listener();}};
}
let app=load(null,true);
assert.equal(app.document.documentElement.dataset.theme,'dark','System dark mode must be applied on startup');
assert(app.select,'A theme selector must be available before choosing a conversation');
assert.equal(app.select.value,'system');
app.select.value='light';app.select.onchange();
assert.equal(app.document.documentElement.dataset.theme,'light');assert.equal(app.stored(),'light');
app.changeSystem(true);assert.equal(app.document.documentElement.dataset.theme,'light','Explicit choice must override system');
app=load('dark',false);assert.equal(app.document.documentElement.dataset.theme,'dark');
app.select.value='system';app.select.onchange();assert.equal(app.document.documentElement.dataset.theme,'light');
app.changeSystem(true);assert.equal(app.document.documentElement.dataset.theme,'dark');
app=load('invalid',false);assert.equal(app.select.value,'system');assert.equal(app.document.documentElement.dataset.theme,'light');
app=load(null,true,true);assert.equal(app.document.documentElement.dataset.theme,'dark');
app.select.value='light';app.select.onchange();assert.equal(app.document.documentElement.dataset.theme,'light');
console.log('PASS: system theme at startup, theme control, remembered choice, explicit override, live system changes, invalid preferences, and unavailable storage.');
