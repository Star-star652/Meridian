// Exercise the actual viewer with an in-memory DOM, decoder, clock and network.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const test=require('node:test');
const script=fs.readFileSync(__dirname+'/../ambient_calendar/static/web-node/finder.js','utf8');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const frame={presence:'present',base:'right',image:'data:image/jpeg;base64,AAAA',age_ms:40,
  target:{x:.8125,y:.5,size:.25}};
async function viewer(hash='#one-time',existing=null){
  const events={},timers=new Set(),requests=[],draw=[],replaced=[];
  let stored=existing;
  const listen=(name,fn)=>events[name]=fn;
  const elements={};
  const ctx=new Proxy({},{get:(_,name)=>(...args)=>draw.push([name,...args])});
  const document={hidden:false,addEventListener:listen,createElement:()=>({}),
    getElementById:id=>elements[id]??={dataset:{},addEventListener:listen,getContext:()=>ctx,
      replaceChildren(...children){this.children=children;}}};
  const context={document,window:{addEventListener:listen},location:{hash,pathname:'/static/web-node/finder.html'},
    sessionStorage:{setItem:(_,value)=>stored=value,getItem:()=>stored,removeItem:()=>stored=null},
    history:{replaceState:(_,__,url)=>replaced.push(url)},performance:{now:()=>0},AbortController,
    Image:class{naturalWidth=240;naturalHeight=320;async decode(){}},
    setTimeout(fn,ms){const task={fn,ms};timers.add(task);return task;},clearTimeout:t=>timers.delete(t),
    fetch:(url,options)=>new Promise(resolve=>{
      const reply=(data,status=200)=>resolve({ok:status===200,status,json:async()=>data});
      requests.push({url,options,reply});
      if(url.endsWith('/claim'))reply({token:'viewer',code:'0123'});
      if(options.method==='DELETE')reply(null);
    })};
  vm.runInNewContext(script,context);
  assert.deepEqual(replaced,hash?['/static/web-node/finder.html']:[]);
  await events.DOMContentLoaded();await tick();
  return {requests,events,document,elements,draw,get stored(){return stored;},
    async advance(ms){
      const task=[...timers].find(t=>t.ms===ms);
      assert.ok(task,'missing timer '+ms);timers.delete(task);task.fn();await tick();
    },
    async reply(seq,frame,status,receiver){requests.at(-1).reply({seq,frame,receiver,code:'0123'},status);await tick();}};
}

test('one-time claim, portrait mirroring, timeout and explicit stop',async()=>{
  const h=await viewer(),{requests,elements,draw}=h;
  assert.equal(requests[0].url,'/viewfinder/claim');
  assert.deepEqual(JSON.parse(requests[0].options.body),{ticket:'one-time'});
  assert.equal(h.stored,'viewer');assert.equal(elements.title.textContent,'0123');
  assert.equal(requests[1].url,'/viewfinder/live?after=0');
  assert.equal(requests[1].options.cache,'no-store');
  assert.equal(requests[1].options.headers.Authorization,'Bearer viewer');
  h.events.pageshow();assert.equal(requests.length,2,'only one outstanding poll');
  await h.reply(4,frame);
  assert.equal(elements.position.textContent,'单人入镜 · 画面左侧');
  assert.match(elements.direction.textContent,/顺时针 −45°/);
  assert.deepEqual(draw.find(d=>d[0]==='scale'),['scale',-1,1]);
  assert.deepEqual(draw.find(d=>d[0]==='strokeRect'),['strokeRect',60,520,240,240]);
  assert.deepEqual(draw.filter(d=>d[0]==='moveTo').map(d=>d[1]),[.30*960,.70*960]);
  await h.advance(0);assert.equal(requests.at(-1).url,'/viewfinder/live?after=4');
  await h.reply(4,null);await h.advance(1360);
  assert.equal(elements.picture.hidden,true);assert.equal(elements.picture.width,0);
  await h.events.click();
  assert.equal(requests.at(-1).options.method,'DELETE');
  assert.equal(requests.at(-1).options.headers.Authorization,'Bearer viewer');
  assert.equal(h.stored,null);
});

test('refresh resumes with token only, hiding discards late frames and 401 ends viewing',async()=>{
  const h=await viewer('','viewer');
  assert.equal(h.requests.length,1);
  await h.reply(1,{...frame,target:{...frame.target,x:.2},base:'left'});
  assert.match(h.elements.position.textContent,/右侧/);assert.match(h.elements.direction.textContent,/逆时针/);
  await h.advance(0);h.document.hidden=true;h.events.visibilitychange();
  assert.ok(h.requests.at(-1).options.signal.aborted);
  await h.reply(2,frame);assert.equal(h.elements.picture.width,0);
  h.document.hidden=false;h.events.visibilitychange();
  assert.equal(h.requests.at(-1).url,'/viewfinder/live?after=1');
  await h.reply(3,{...frame,presence:'multiple',base:'hold'});
  assert.equal(h.elements.position.textContent,'多人入镜');
  assert.equal(h.draw.filter(d=>d[0]==='strokeRect').length,1);
  await h.advance(0);await h.reply(4,null,401);
  assert.equal(h.stored,null);assert.equal(h.elements.picture.hidden,true);
  assert.equal(h.elements.title.textContent,'取景已结束');
});

test('delayed JPEGs and repeated sequence numbers never refresh a picture',async()=>{
  const h=await viewer();
  await h.reply(1,{...frame,age_ms:1400});
  assert.equal(h.draw.length,0);
  await h.advance(0);await h.reply(2,{...frame,presence:'absent',target:null,base:'idle'});
  assert.equal(h.elements.position.textContent,'未入镜');
  await h.advance(0);await h.reply(2,frame);
  assert.equal(h.draw.filter(d=>d[0]==='drawImage').length,1);
  await h.advance(1360);
  assert.equal(h.elements.picture.width,0);
});

test('receiver changes even while waiting and is never inferred from face intent',async()=>{
  const h=await viewer(),el=h.elements;
  await h.reply(1,null,200,{state:'offline',j1_mdeg:1801});
  assert.equal(el.receiver.textContent,'底座未接手');
  assert.equal(el.waiting.hidden,false);
  await h.advance(0);await h.reply(1,null,200,{state:'preview',j1_mdeg:null});
  assert.equal(el.receiver.textContent,'仅预览方向');
  await h.advance(80);await h.reply(2,frame,200,{state:'ready',j1_mdeg:1801});
  assert.match(el.direction.textContent,/顺时针/);
  assert.equal(el.receiver.textContent,'底座已接手 · J1 +1.801°');
  await h.advance(0);await h.reply(3,frame,200,{state:'moving',j1_mdeg:null});
  assert.equal(el.receiver.textContent,'底座转动中');
  await h.advance(0);await h.reply(4,frame,200,{state:'arrived',j1_mdeg:-451});
  assert.equal(el.receiver.textContent,'底座到位反馈 · J1 -0.451°');
  await h.advance(0);await h.reply(5,frame);
  assert.equal(el.receiver.textContent,'底座状态未知');
  await h.advance(0);await h.reply(6,frame,200,{state:'toString',j1_mdeg:349});
  assert.equal(el.receiver.textContent,'底座状态未知');
});

test('stale receiver status is cleared on timeout, HTTP failure, offline and hide',async()=>{
  const h=await viewer(),el=h.elements;
  const ready={state:'ready',j1_mdeg:0};
  await h.reply(1,null,200,ready);
  await h.advance(2500);
  assert.equal(el.receiver.textContent,'底座状态未知');
  await h.advance(0);await h.reply(2,frame,200,ready);
  await h.advance(0);await h.reply(3,null,500);
  assert.equal(el.receiver.textContent,'底座状态未知');
  assert.equal(el.picture.hidden,true);
  await h.advance(800);await h.reply(4,frame,200,ready);
  h.events.offline();
  assert.equal(el.receiver.textContent,'底座状态未知');
  await h.advance(0);await h.reply(5,frame,200,ready);
  h.document.hidden=true;h.events.visibilitychange();
  assert.equal(el.receiver.textContent,'底座状态未知');
});
