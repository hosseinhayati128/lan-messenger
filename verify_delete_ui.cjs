// DOM checks for deletion controls and invalidation of already loaded older pages.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const {parseHTML}=require('linkedom');
const html=fs.readFileSync(require('node:path').join(__dirname,'messenger.html'),'utf8');
const {document,window}=parseHTML(html);
Object.defineProperty(document.getElementById('theme'),'value',{value:'system',writable:true});
window.HTMLElement.prototype.focus=function(){};
const context=vm.createContext({document,window,Event:window.Event,Intl,Map,Set,Array,Boolean,String,Number,Math,Date,URL,console,fetch:()=>new Promise(()=>{}),setInterval:()=>{},setTimeout:()=>{},clearTimeout:()=>{}});
for(const script of html.matchAll(/<script>([\s\S]*?)<\/script>/g))vm.runInContext(script[1],context);
const run=code=>vm.runInContext(code,context),el=id=>document.getElementById(id);
(async()=>{
 run("me={id:'a',name:'Alice',ip:'192.168.1.2'};peer='b';newest=[{id:1,sender:'b',body:'A received message',sent:1}];renderMessages(true)");
 assert(document.querySelector('.delete-message'),'Received messages must offer deletion');
 const dialog=el('delete-dialog');dialog.showModal=()=>{dialog.open=true;};dialog.close=()=>{dialog.open=false;dialog.dispatchEvent(new window.Event('close'));};
 document.querySelector('.delete-message').click();
 assert.equal(dialog.open,true);assert.equal(el('delete-preview').textContent,'A received message');
 assert.equal(el('delete-both').textContent,'Delete for both');
 el('delete-cancel').click();assert.equal(dialog.open,false);
 run("savedRefresh=refresh;refresh=async()=>{};api=async()=>({ok:true});");
 document.querySelector('.delete-message').click();
 await el('delete-me').onclick();
 assert.equal(dialog.open,false);assert.equal(document.querySelectorAll('[data-message]').length,0);
 // Failed deletes keep the dialog open and the message visible, with retry available.
 run("newest=[{id:2,sender:'a',body:'Keep on error',sent:2}];renderMessages(true);api=async()=>{throw Error('Connection lost')}");
 document.querySelector('.delete-message').click();await el('delete-both').onclick();
 assert.equal(dialog.open,true);assert.equal(el('delete-error').textContent,'Connection lost');
 assert.equal(el('delete-both').disabled,false);assert.equal(document.querySelectorAll('[data-message]').length,1);
 el('delete-cancel').click();
 // Remote deletion revisions must invalidate cached older pages, not reintroduce them.
 run(`refresh=savedRefresh;refreshBusy=false;historyRevision=0;older=[{id:3,sender:'a',body:'Stale older page',sent:3}];newest=[{id:104,sender:'a',body:'Old latest',sent:4}];devices=[];
 api=async path=>path==='/api/state'?{me,csrf:'x',url:'http://test/',devices:[],aliases:{},history_revision:1,unread:0}:path.startsWith('/api/history')?{messages:[{id:105,sender:'a',body:'Current message',sent:5}],more:false}:{ok:true};`);
 await run('refresh()');
 assert.equal(document.querySelector('[data-message="3"]'),null);
 assert.equal(document.querySelector('[data-message="104"]'),null);
 assert(document.querySelector('[data-message="105"]'));
 console.log('PASS: received-message controls, confirmation/cancel, local deletion, recoverable errors, and remote deletion invalidating older pages.');
})().catch(error=>{console.error(error);process.exitCode=1;});
