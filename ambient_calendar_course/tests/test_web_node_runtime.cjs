/* Exercise the actual runtime with DOM/media/network stubs, never a browser. */
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const {webcrypto}=require('node:crypto');
const root=path.join(__dirname,'../ambient_calendar/static/web-node');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
class Element{
  constructor(){this.value='';this.checked=false;this.hidden=false;this.textContent='';this.children=[];this.dataset={};this.listeners={};this.style={setProperty(){}};}
  addEventListener(type,fn){(this.listeners[type]??=[]).push(fn);}
  setAttribute(key,value){this[key]=value;}
  async fire(type){for(const fn of this.listeners[type]??[])await fn({preventDefault(){},target:this});await tick();}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=[...items];}
  get options(){return this.children;}
  showModal(){this.open=true;}
  close(){this.open=false;for(const fn of this.listeners.close??[])fn({});}
}
function harness(camera=false,simulated=false,firstLogin=false,microphone=false,dispatch=null,interpret=null,baseState=null,savedPrefs=null,demo=false){
  const html=fs.readFileSync(path.join(root,'index.html'),'utf8');
  const elements=Object.fromEntries([...html.matchAll(/\bid="([^"]+)"/g)].map(match=>[match[1],new Element()]));
  const document=new Element();document.hidden=false;document.getElementById=id=>{assert.ok(elements[id],id);return elements[id];};document.createElement=()=>new Element();
  const external=simulated==='orin';
  const plays=[];
  const storage=new Map([['meridian.web.preferences',JSON.stringify(savedPrefs??{camera,microphone,output:external?'orin':simulated?'simulation':'screen'})]]);
  if(firstLogin)storage.clear();
  const store={getItem:key=>storage.get(key)??null,setItem:(key,value)=>storage.set(key,value),removeItem:key=>storage.delete(key)};
  const requests=[],timers=[],heartbeats=[],inputs=[];let resolveAgenda,resolveText,feed,vision,now=0;
  const response=body=>({ok:true,status:200,json:async()=>body});
  const context={document,location:{search:demo?'?v=34&demo=1':''},localStorage:store,sessionStorage:store,crypto:webcrypto,AbortController,DOMException,URLSearchParams,Intl,Date,performance:{now:()=>now},isSecureContext:true,navigator:{},
    setTimeout(fn,ms){const t=setTimeout(fn,ms);t.unref();timers.push({fn,ms,t});return t;},clearTimeout,
    setInterval(fn,ms){timers.push({fn,ms,interval:true});},clearInterval(){},console,
    addEventListener(){},MeridianCharacter:{mount:()=>({greet(){elements.greetings=(elements.greetings||0)+1;},setFolded(value){elements.companion.dataset.folded=value;}})},
    AmbientBrowserAudio:{async openCapture(cb,_ended,_signal,id){inputs.push(['mic',id]);feed=cb;return {close(){feed=null;}};},resample:async s=>s,encodeWav:()=>new Uint8Array(0)},
    MeridianVision:class{
      constructor(_video,onPresence){this.onPresence=onPresence;vision=this;}
      async start(id){inputs.push(['camera',id]);this.stream={};}
      stop(){this.stream=null;this.stopped=true;}
    },
    fetch:async(url,options)=>{
      requests.push({url,options});
      if(demo==='offline')throw new TypeError('offline');
      if(firstLogin&&url==='/api/web-node/config'){
        if(options.headers.Authorization!=='Bearer sample')return {ok:false,status:401,json:async()=>({detail:'auth'})};
        return response({name:'Jetson',assistant_enabled:true,capabilities:{companion_simulation:true},
          default_output:'simulation',defaults:{speech:'local',calendar:'calendar-node',assistant:'calendar-node'},
          processors:[{id:'local',name:'Relay',roles:['speech','calendar','assistant']},
                      {id:'calendar-node',name:'Meridian Node',roles:['calendar','assistant']}]});
      }
      if(url==='/api/web-node/config')return response({name:'Isolated node',timezone:'Asia/Shanghai',assistant_enabled:!!dispatch,capabilities:{companion_simulation:true,jetson_speaker:external,agenda_intent:!!interpret,base_follow:!!baseState},defaults:{},processors:[{id:'local',name:'Test',roles:['speech','calendar','assistant']}]});
      if(interpret&&url==='/api/web-node/agenda-intent')return response(await interpret(JSON.parse(options.body)));
      if(dispatch&&/^\/api\/web-node\/(requests|receipts)/.test(url))return response(await dispatch(url,options));
      if(url==='/api/web-node/companion'){
        const body=JSON.parse(options.body),result={mode:'simulation',commands:[]};
        if(baseState)Object.assign(result,{server_ms:1800000000000+now,base_state:baseState});
        if(external){
          result.mode='orin';
          if(body.event==='open')assert.equal(body.output,'orin');
          if(body.event==='play')return new Promise(resolve=>plays.push({body,signal:options.signal,
            finish:playback=>resolve(response({...result,playback}))}));
          if(body.event==='card')return response({...result,card_seq:body.seq});
          if(body.event==='report')return new Promise(resolve=>{resolveAgenda=()=>resolve(response({...result,
            card_seq:body.seq,agenda:{date:'2026-12-17',timezone:'Asia/Shanghai',items:['第一项','第二项'].map(title=>({title,kind:'event',status:'active'}))}}));});
        }
        if(body.event==='card')return response({...result,commands:[{device:'speaker',action:'say',duration_ms:20}]});
        if(body.event==='report')return new Promise(resolve=>{resolveAgenda=()=>resolve(response({...result,
          commands:[{device:'speaker',action:'say',duration_ms:20}],
          agenda:{date:'2026-12-17',timezone:'Asia/Shanghai',items:['第一项','第二项'].map(title=>({title,kind:'event',status:'active'}))}}));});
        return response(result);
      }
      if(url.startsWith('/api/web-node/agenda'))return new Promise(resolve=>{resolveAgenda=()=>resolve(response({date:'2026-11-27',timezone:'Asia/Shanghai',items:[{id:'private',title:'私密安排',kind:'task',due_at:'2026-11-27T12:00:00Z',status:'active'}]}));});
      if(url.startsWith('/api/web-node/transcriptions?'))
        return new Promise(resolve=>{resolveText=text=>resolve(response({status:'done',text}));});
      if(url==='/api/web-node/heartbeat'){
        const outcome=heartbeats.shift();
        if(outcome instanceof Error)throw outcome;
        if(typeof outcome==='function')return outcome();
        if(outcome)return {ok:false,status:outcome,json:async()=>{throw new Error('not JSON');}};
        return response({ok:true});
      }
      throw new Error('Unexpected API '+url);
    }};
  context.window=context;vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(root,'core.js'),'utf8'),context);
  vm.runInContext(fs.readFileSync(path.join(root,'companion.js'),'utf8'),context);
  vm.runInContext(fs.readFileSync(path.join(root,'app.js'),'utf8'),context);
  const click=async text=>{const button=elements.actions.children.find(element=>element.textContent===text);assert.ok(button,`Missing button ${text}`);await button.fire('click');};
  return {elements,document,requests,heartbeats,plays,click,get vision(){return vision;},resolveAgenda:()=>resolveAgenda(),
    inputs,devices(list){context.navigator.mediaDevices={enumerateDevices:async()=>list};},
    macCamera(list,getUserMedia){context.navigator.platform='MacIntel';context.navigator.mediaDevices={enumerateDevices:async()=>list,getUserMedia};},
    get savedPrefs(){return JSON.parse(storage.get('meridian.web.preferences'));},
    get micOpen(){return !!feed;},get manual(){return JSON.parse(storage.get('meridian.web.manual')||'false');},
    abortAudioLoad(){context.AmbientBrowserAudio.openCapture=async()=>{throw new DOMException('load failed','AbortError');};},
    enableDisplay(){document.documentElement=new Element();document.querySelector=()=>null;context.navigator.standalone=false;
      vm.runInContext(fs.readFileSync(path.join(root,'pwa.js'),'utf8'),context);},
    resolveText:text=>resolveText(text),speak(){feed(new Float32Array(9600).fill(.1),Date.now(),16000);},
    silence(seconds=2.5){feed(new Float32Array(16000*seconds),Date.now(),16000);},
    async advance(ms,delay=ms,interval=false){
      now+=ms;
      const timer=timers.findLast(t=>t.ms===delay&&(!interval||t.interval));
      assert.ok(timer,'missing timer '+delay);
      if(timer.t)clearTimeout(timer.t);await timer.fn();await tick();
    }};
}
(async()=>{
  let now=0;
  const ctx={window:{},performance:{now:()=>now},setTimeout,clearTimeout,DOMException,AbortController};vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(root,'companion.js'),'utf8'),ctx);
  const frames=[],errors=[];
  const delayed={json:(_,event)=>new Promise((resolve,reject)=>frames.push({event,resolve,reject}))};
  const bridge=new ctx.window.MeridianCompanion(delayed,'fixture','run',true,new Element(),error=>errors.push(error));
  for(let i=0;i<6;i++){bridge.seen({x:.1*i,y:.5,size:.2});now+=50;}
  assert.equal(frames.length,1,'a burst sends one immediate greeting');
  for(let i=0;i<12;i++){now+=100;bridge.seen({x:.6,y:.5,size:.2});}
  assert.equal(frames.length,2,'slow replies bound the in-flight requests without a queue');
  frames[1].resolve({mode:'simulation',stage:'wake',commands:[{device:'screen',action:'nod',calls:[]}]});
  frames[0].reject(Object.assign(new Error('older frame'),{status:409}));await tick();
  assert.equal(frames.length,2,'late responses never trigger a replay');
  assert.equal(bridge.svg.dataset.gesture,'nod','greetings are rendered on the screen');
  bridge.seen({x:.8,y:.5,size:.2});
  assert.equal(frames[2].event.target.x,.8,'send fresh coordinates instead of replaying stale frames');
  for(let i=0;i<8;i++){now+=20;bridge.hold();bridge.seen({x:.8,y:.5,size:.2});}
  assert.equal(frames.length,3,'repeated short dropouts never flap between hold and attend');
  bridge.interrupt('lost');
  assert.equal(frames[3].event.event,'lost','stop bypasses the frame limit');
  for(const frame of frames.slice(2))frame.resolve({mode:'simulation',commands:[]});
  await tick();assert.equal(bridge.inFlight,0);assert.equal(errors.length,0);
  const queue=[],states=[];
  const tracking=new ctx.window.MeridianCompanion({
    json:(_,body,{signal})=>new Promise(resolve=>queue.push({body,signal,reply:(server_ms,base_state='ready')=>resolve({server_ms,base_state,commands:[],mode:'simulation'})}))
  },'camera','run',true,new Element(),error=>errors.push(error),'simulation',{baseFollow:true,onBaseState:value=>states.push(value)});
  const position={x:.1,y:.4,size:.3},epoch=1800000000000;
  tracking.seen(position,now);assert.equal(queue[0].body.event,'keepalive','no server time yet');
  now+=251;queue[0].reply(epoch,'planning');await tick();
  now+=349;
  tracking.seen(position,now);assert.equal(queue[1].body.event,'keepalive','slow synchronization cannot date a new frame');
  now+=250;queue[1].reply(epoch+500);await tick();
  tracking.seen(position,now-201);tracking.seen(position,now+20);tracking.seen(position);
  assert.equal(queue.length,2,'stale, future and missing capture times are discarded');
  tracking.seen(position,now-35);assert.equal(queue[2].body.captured_at_ms,epoch+465,'calibration never adds half the RTT');
  const baseTime=now;
  for(let i=0;i<2;i++){now+=100;tracking.seen(position,now);}
  assert.equal(queue.length,5,'positions do not wait on the previous response');
  now+=95;tracking.seen(position,now);
  assert.equal(queue.length,5,'bounded to three even during camera bursts');
  now+=5;tracking.seen(position,now);
  assert.equal(queue.length,6,'fresh position replaces expired request');
  assert.ok(queue[2].signal.aborted);
  assert.equal(queue[5].body.captured_at_ms,epoch+800,'skipped capture never replays');
  queue[5].reply(epoch+800);await tick();
  queue[4].reply(epoch+700,'unavailable');await tick();
  assert.equal(states.at(-1),'ready','an older reply cannot replace a newer one');
  now+=100;tracking.seen(position,now);
  assert.equal(queue.length,7);
  tracking.hold();
  assert.ok(queue[3].signal.aborted&&queue[6].signal.aborted,'loss cancels every in-flight position');
  assert.equal(queue[7].body.event,'keepalive','hold bypasses position limits');
  now+=100;tracking.seen(position,now);
  assert.equal(queue.length,8,'new positions cannot overtake hold');
  queue[7].reply(epoch+1000);queue[2].reply(epoch-1000,'unavailable');
  queue[3].reply(epoch+600);queue[6].reply(epoch+900);await tick();
  assert.equal(states.at(-1),'ready');assert.equal(tracking.inFlight,0);
  assert.equal(now,baseTime+500);
  for(let i=1;i<=5;i++){
    now+=100;tracking.seen(position,now);
    assert.equal(queue.length,8+i,'every fresh 10 Hz sample is sent');
    assert.equal(queue.at(-1).body.captured_at_ms,epoch+1000+i*100);
    queue.at(-1).reply(epoch+1000+i*100);await tick();
  }
  now+=250;tracking.seen(position,now-201);
  assert.equal(queue.at(-1).body.event,'keepalive','201 ms old sample drops tracking');
  queue.at(-1).reply(epoch+1750);await tick();
  now+=100;tracking.seen(position,now-200);
  assert.equal(queue.at(-1).body.captured_at_ms,epoch+1650,'the 200 ms limit is inclusive');
  queue.at(-1).reply(epoch+1850);await tick();
  assert.equal(errors.length,0);
  let motion='unknown';
  const feedback=new ctx.window.MeridianCompanion({async json(){
    return {mode:'simulation',server_ms:epoch+now,base_state:'ready',commands:[],follow:{reason:'sent'},motion};
  }},'camera','feedback',true,new Element(),e=>errors.push(e),'simulation',{baseFollow:true});
  feedback.calibrate(epoch+now,now);
  for(const [state,label] of [['unknown','等待底座反馈'],['waiting','等待稳定方向'],
    ['settling','底座等待姿态稳定'],
    ['sent','底座已接收目标'],['moving','正在转动'],['arrived','已到位'],['ready','方向已送达']]){
    motion=state;now+=100;feedback.seen(position,now);await tick();
    assert.equal(feedback.followLabel(),label);
  }
  now+=100;motion='moving';feedback.seen(position,now);await tick();
  now+=401;assert.notEqual(feedback.followLabel(),'正在转动','expired feedback must clear');
  feedback.hold();await tick();assert.equal(feedback.followLabel(),'等待人脸');
  const uncalibrated=[];
  const audioOnly=new ctx.window.MeridianCompanion({async json(_,body){
    uncalibrated.push(body);
    return {mode:'orin',commands:[],stage:'listening'};
  }},'camera','noclock',true,new Element(),e=>errors.push(e),'orin',{baseFollow:true});
  audioOnly.calibrate(epoch+now-390,now-410);
  audioOnly.seen(position,now-18);await tick();
  audioOnly.activate();await audioOnly.ready;
  assert.equal(uncalibrated.at(-1).acquired,true,'an unsynced camera can still activate the speaker');
  assert.equal(uncalibrated.some(r=>r.event==='seen'||r.target),false);
  await audioOnly.interrupt('multiple');assert.equal(audioOnly.acquired,false);
  const duringSetup=[];
  const recovered=new ctx.window.MeridianCompanion({async json(_,body){
    duringSetup.push(body);return {mode:'orin',commands:[]};
  }},'camera','status',true,new Element(),e=>errors.push(e),'orin',{baseFollow:true,heartbeatStatus:true});
  recovered.receipt({server_ms:epoch,base_state:'planning'});
  for(let i=0;i<32;i++)recovered.seen(position,now-50+i);
  assert.equal(duringSetup.length,0,'no duplicate probes or positions while awaiting the policy');
  recovered.receipt({server_ms:epoch+3135,base_state:'ready',base_source:'deepseek',receiver_online:false,policy_ms:3135});
  recovered.receipt({server_ms:epoch+80,base_state:'planning'});
  assert.equal(recovered.policySource,'deepseek','late planning replies do not hide the new receipt');
  assert.match(recovered.followLabel(),/底座未接手/);
  recovered.activate();await recovered.ready;
  assert.equal(duringSetup.at(-1).acquired,true);
  assert.equal(duringSetup.length,1,'the speaker can still be activated');
  const positions=[];
  const slow=new ctx.window.MeridianCompanion({async json(_,body){
    positions.push(body);
    return {mode:'simulation',server_ms:epoch+now,base_state:'ready',commands:[],
      follow:{reason:body.event==='seen'?'no_receiver':'waiting'}};
  }},'camera','slow',true,new Element(),e=>errors.push(e),'simulation',{baseFollow:true});
  slow.calibrate(epoch+now-450,now-707);
  assert.match(slow.followLabel(),/网络慢/);
  assert.equal(slow.health().synced,false);
  // A heartbeat can restore calibration. No old position may be replayed.
  slow.calibrate(epoch+now-20,now-40);
  slow.calibrate(epoch+now-130,now-240);
  assert.equal(positions.length,0);
  now+=250;slow.seen(position,now-18);await tick();
  assert.equal(positions[0].captured_at_ms,epoch+now-38,'a worse response cannot displace the best recent clock');
  assert.equal(slow.followLabel(),'底座未接手');
  assert.equal(slow.health().submitted,1);
  slow.hold();await tick();assert.equal(slow.followLabel(),'等待人脸');
  now+=15001;slow.calibrate(epoch+now-300,now-501);
  assert.equal(slow.health().synced,false,'slow replies do not prolong the calibration window');
  slow.seen(position,now-15);assert.equal(positions.at(-1).event,'keepalive');
  await tick();assert.equal(slow.health().submitted,1,'a new clock never replays the dropped sample');
  const passive=[];
  const regular=new ctx.window.MeridianCompanion({async json(_,body){
    passive.push(body.event);return {mode:'simulation',commands:[]};
  }},'camera','regular',true,new Element(),e=>errors.push(e));
  regular.seen(position);await tick();
  now+=250;regular.seen(position);now+=229;regular.seen(position);
  assert.deepEqual(passive,['seen'],'regular mode still throttles through 479 ms');
  now++;regular.seen(position);await tick();
  assert.deepEqual(passive,['seen','seen']);
  const phone=harness(false,false,true);await tick();await phone.click('节点设置');
  assert.equal(phone.elements.processorSettings.hidden,true);
  for(const id of ['speechNode','calendarNode','assistantNode'])phone.elements[id].value='local';
  phone.elements.token.value='sample';phone.elements.useCamera.checked=false;phone.elements.useMicrophone.checked=false;
  await phone.elements.settingsForm.fire('submit');
  assert.equal(phone.elements.calendarNode.value,'calendar-node');
  assert.equal(phone.elements.assistantNode.value,'calendar-node');
  assert.equal(phone.elements.voiceOutput.value,'simulation');
  await phone.click('开始使用');await phone.click('开始汇报');await phone.click('明天');
  assert.equal(JSON.parse(phone.requests.filter(r=>r.url.endsWith('/companion')).at(-1).options.body).processor,'calendar-node');
  await phone.elements.endSession.fire('click');
  // The system default can be a nearby iPhone, even on a Mac.
  const mac=harness(true,false,false,true);
  const sources=[
    {kind:'videoinput',deviceId:'phone-camera',label:'iPhone Camera'},
    {kind:'audioinput',deviceId:'phone-mic',label:'iPhone Microphone'},
    {kind:'videoinput',deviceId:'local-camera',label:'FaceTime HD Camera'},
    {kind:'audioinput',deviceId:'local-mic',label:'MacBook Pro Microphone'}
  ];
  mac.devices(sources);await tick();await mac.click('节点设置');
  for(const [name,id] of [['cameraInput','local-camera'],['micInput','local-mic']]){
    const field=mac.elements[name];
    assert.ok(field.options.some(o=>o.value===id&&o.textContent),'a labelled input is selectable');
    field.value=id;await field.fire('change');
  }
  await mac.elements.settingsForm.fire('submit');
  assert.deepEqual(mac.inputs,[],'listing and saving inputs must not start capture');
  assert.equal(mac.savedPrefs.cameraId,'local-camera');assert.equal(mac.savedPrefs.micId,'local-mic');
  const reopened=harness(true,false,false,true,null,null,null,mac.savedPrefs);
  reopened.devices(sources);await tick();await reopened.click('开始使用');
  assert.deepEqual(reopened.inputs.slice().sort(),[['camera','local-camera'],['mic','local-mic']]);
  const beats=reopened.requests.filter(r=>r.url.endsWith('/heartbeat'));
  assert.ok(beats.length);assert.doesNotMatch(JSON.stringify(beats),/local-camera|local-mic|FaceTime|MacBook/);
  await reopened.elements.endSession.fire('click');
  // Browsers may hide hardware identities until media permissions are granted.
  const masked=harness(true,false,false,true,null,null,null,mac.savedPrefs);
  masked.devices(['videoinput','audioinput'].map(kind=>({kind,deviceId:'',label:''})));
  await tick();await masked.click('节点设置');await masked.elements.settingsForm.fire('submit');
  assert.equal(masked.savedPrefs.cameraId,'local-camera');assert.equal(masked.savedPrefs.micId,'local-mic');
  assert.deepEqual(masked.inputs,[]);
  const probe=harness(true,false,false,true,null,null,null,{...mac.savedPrefs,cameraId:'expired'});
  let closed=0;
  probe.macCamera(sources,async query=>{
    assert.equal(query.video.deviceId.exact,'local-camera');assert.equal(query.audio,false);
    return {getTracks:()=>[{label:'FaceTime HD Camera',getSettings:()=>({deviceId:'local-camera'}),stop:()=>closed++}]};
  });
  await tick();await probe.click('节点设置');
  assert.equal(probe.elements.checkCamera.hidden,false);
  const count=probe.requests.length;
  await probe.elements.checkCamera.fire('click');
  assert.equal(probe.requests.length,count,'no network request for a local camera test');
  assert.equal(closed,1);assert.deepEqual(probe.inputs,[]);
  assert.match(probe.elements.cameraResult.textContent,/已试开并选中 FaceTime HD Camera/);
  await probe.elements.settingsForm.fire('submit');
  assert.equal(probe.savedPrefs.cameraId,'mac-internal-camera');
  assert.equal(probe.savedPrefs.micId,'local-mic');
  await probe.click('开始使用');
  assert.ok(probe.inputs.some(([type,id])=>type==='camera'&&id==='mac-internal-camera'));
  await probe.elements.endSession.fire('click');
  const h=harness();await tick();await h.click('开始使用');await h.click('开始汇报');await h.click('明天');
  assert.equal(h.elements.headline.textContent,'正在查看日程。');
  h.document.hidden=true;await h.document.fire('visibilitychange');h.resolveAgenda();await tick();await tick();
  assert.equal(h.elements.headline.textContent,'已暂停。');assert.equal(h.elements.dateLine.hidden,true,'late reply cannot reveal an agenda after backgrounding');
  const p=harness(true);await tick();await p.click('开始使用');p.vision.onPresence({state:'present',target:{x:.5,y:.5,size:.2}});await p.click('开始汇报');await p.click('明天');
  p.vision.onPresence({state:'multiple',target:null});p.resolveAgenda();await tick();await tick();
  assert.equal(p.elements.headline.textContent,'先停一下。');assert.equal(p.elements.dateLine.hidden,true,'new faces cannot receive a previous private result');
  const q=harness();await tick();await q.click('开始使用');await q.click('开始汇报');await q.click('键入');q.elements.queryText.value='请调整明天的日程';await q.elements.textForm.fire('submit');
  assert.match(q.elements.support.textContent,/OpenClaw 暂未启用/);assert.equal(q.requests.some(request=>request.url.includes('/requests')||request.url.includes('/agenda')),false,'disabled model requests must not dispatch or masquerade as read-only queries');
  const events=h=>h.requests.filter(r=>r.url==='/api/web-node/companion').map(r=>JSON.parse(r.options.body).event);
  assert.deepEqual(events(p),[],'screen-only mode never contacts the simulator');
  const payloads=h=>h.requests.filter(r=>r.url==='/api/web-node/companion').map(r=>JSON.parse(r.options.body));
  assert.equal(p.elements.baseFollowOption.hidden,true);
  const opt=harness(true,false,false,false,null,null,'ready');await tick();await opt.click('节点设置');
  assert.equal(opt.elements.baseFollowOption.hidden,false);assert.equal(opt.elements.baseFollow.checked,true);
  opt.elements.useCamera.checked=false;await opt.elements.useCamera.fire('change');
  assert.equal(opt.elements.baseFollowOption.hidden,true);assert.equal(opt.elements.baseFollow.disabled,true);
  opt.elements.useCamera.checked=true;await opt.elements.useCamera.fire('change');assert.equal(opt.elements.baseFollow.checked,true);
  await opt.elements.settingsForm.fire('submit');
  assert.deepEqual(events(opt),[]);assert.ok(!opt.vision.stream,'saving does not start the camera');
  const live={state:'present',target:position};
  const stage=harness(true,'orin',false,true,null,null,'unavailable',null,true);
  await tick();await stage.click('节点设置');
  assert.ok(stage.elements.baseFollowOption.hidden);
  assert.match(stage.elements.connectionStatus.textContent,/手动演示/);
  stage.elements.baseFollow.checked=false;
  await stage.elements.settingsForm.fire('submit');
  assert.equal(stage.savedPrefs.baseFollow,true);
  await stage.click('开始使用');stage.vision.onPresence(live);await stage.advance(1000);
  assert.equal(stage.elements.headline.textContent,'准备好了。');
  assert.doesNotMatch(stage.elements.captureStatus.textContent,/DeepSeek|底座未接手|方向已送达/);
  for(const [x,intent] of [[.5,'居中'],[.62,'↻ 顺时针'],[.54,'等待稳定'],[.5,'居中'],[.4,'↺ 逆时针']]){
    stage.vision.onPresence({state:'present',target:{...position,x}});
    assert.ok(stage.elements.captureStatus.textContent.endsWith('跟随意图 '+intent));
    assert.equal(stage.elements.companion.dataset.folded,false);
  }
  stage.vision.onPresence({state:'lost',target:null});
  assert.match(stage.elements.captureStatus.textContent,/等待人脸/);
  stage.vision.onPresence(live);
  assert.deepEqual(events(stage),['open']);
  assert.equal(payloads(stage)[0].base_follow,undefined);
  assert.ok(stage.requests.filter(r=>r.url.endsWith('/heartbeat')).every(r=>JSON.parse(r.options.body).target===null));
  await stage.click('开始汇报');await stage.click('明天');await tick();
  stage.resolveAgenda();await tick();await tick();
  assert.equal(stage.plays[0].body.index,0);
  assert.equal(payloads(stage).find(p=>p.event==='activate').acquired,true);
  await stage.elements.endSession.fire('click');
  const backup=harness(true,false,false,true,null,null,'busy',null,true);
  await tick();await backup.click('开始使用');backup.vision.onPresence(live);
  assert.ok(backup.micOpen);backup.heartbeats.push(503,503);
  await backup.advance(1000);await backup.advance(17000,1000);
  assert.ok(backup.vision.stream&&!backup.micOpen);
  assert.deepEqual(events(backup),[]);
  assert.equal(backup.elements.screen.dataset.phase,'wake');
  backup.vision.onPresence({state:'lost',target:null});await backup.advance(8100,250);
  assert.ok(backup.elements.companion.dataset.folded);
  backup.vision.onPresence({state:'present',target:{...position,x:.75}});
  assert.equal(backup.elements.companion.dataset.folded,false);
  assert.match(backup.elements.captureStatus.textContent,/跟随意图 ↻ 顺时针/);
  await backup.elements.endSession.fire('click');
  const offline=harness(true,'orin',false,true,null,null,'busy',null,'offline');
  await tick();await offline.click('开始使用');offline.vision.onPresence(live);
  assert.ok(offline.vision.stream&&!offline.micOpen);
  assert.equal(offline.elements.screen.dataset.phase,'wake');
  assert.deepEqual(events(offline),[]);
  await offline.elements.endSession.fire('click');
  opt.vision.start=async()=>{opt.vision.stream={};opt.vision.onPresence(live,0);};
  await opt.click('开始使用');
  assert.deepEqual(events(opt),['open'],'startup never replays a cached camera sample');
  assert.equal(payloads(opt)[0].base_follow,true);assert.equal(payloads(opt)[0].output,undefined);
  assert.doesNotMatch(opt.elements.captureStatus.textContent,/跟随已开启/);
  await opt.advance(250,250,true);opt.vision.onPresence(live,223);await tick();
  assert.equal(payloads(opt)[1].captured_at_ms,epoch+223);
  opt.vision.onPresence({state:'lost',target:null},249);await tick();
  assert.deepEqual(events(opt),['open','seen','keepalive']);
  await opt.click('开始汇报');await opt.click('明天');opt.resolveAgenda();await tick();
  assert.equal(opt.elements.headline.textContent,'私密安排','the screen retains its original agenda route');
  await opt.advance(500,250,true);opt.vision.onPresence(live,750);await tick();
  assert.equal(events(opt).at(-1),'seen');
  await opt.advance(500,250,true);assert.equal(events(opt).at(-1),'keepalive','a frozen camera drops tracking before agenda timeout');
  opt.vision.onPresence(live,1250);await tick();assert.equal(events(opt).at(-1),'seen');
  opt.vision.onPresence({state:'multiple',target:null},1250);await tick();assert.equal(events(opt).at(-1),'multiple');
  opt.document.hidden=true;await opt.document.fire('visibilitychange');assert.equal(events(opt).at(-1),'close');
  assert.equal(opt.requests.findLast(r=>r.url.endsWith('/companion')).options.keepalive,true);
  opt.document.hidden=false;await opt.document.fire('visibilitychange');
  assert.equal(events(opt).at(-1),'close');assert.ok(!opt.vision.stream,'returning to the page never starts the camera');
  await opt.click('开始使用');assert.equal(events(opt).at(-1),'open');assert.equal(payloads(opt).at(-1).base_follow,true);
  await opt.elements.endSession.fire('click');
  await opt.click('节点设置');assert.equal(opt.elements.baseFollow.checked,true);
  opt.elements.baseFollow.checked=false;await opt.elements.settingsForm.fire('submit');
  assert.equal(opt.savedPrefs.baseFollow,false);
  const restored=harness(true,false,false,false,null,null,'ready',opt.savedPrefs);await tick();
  await restored.click('节点设置');assert.equal(restored.elements.baseFollow.checked,false);
  restored.elements.useCamera.checked=false;await restored.elements.useCamera.fire('change');
  await restored.elements.settingsForm.fire('submit');await restored.click('节点设置');
  restored.elements.useCamera.checked=true;await restored.elements.useCamera.fire('change');
  assert.equal(restored.elements.baseFollow.checked,false,'turning the camera back on preserves an opt-out');
  await restored.elements.settingsForm.fire('submit');await restored.click('开始使用');
  restored.vision.onPresence(live,0);await tick();assert.deepEqual(events(restored),[]);
  await restored.elements.endSession.fire('click');
  const noCamera=harness(false,false,false,false,null,null,'ready');await tick();await noCamera.click('开始使用');
  assert.deepEqual(events(noCamera),[]);assert.ok(!noCamera.vision.stream);
  const noBase=harness(true,'orin',false,false,null,null,'unavailable');await tick();
  assert.ok(!noBase.vision.stream);await noBase.click('开始使用');
  assert.equal(payloads(noBase)[0].output,'orin');assert.equal(payloads(noBase)[0].base_follow,true);
  assert.match(noBase.elements.captureStatus.textContent,/DeepSeek 未返回有效策略/);
  await noBase.elements.endSession.fire('click');
  for(const [status,text] of [['waiting','等待 Mac 连接 DeepSeek'],['busy','等待另一台相机结束跟随']]){
    const phone=harness(true,false,false,false,null,null,status);await tick();await phone.click('开始使用');
    assert.ok(phone.elements.captureStatus.textContent.includes(text));
    await phone.elements.endSession.fire('click');
  }
  for(const reason of ['multiple','hidden']){
    const s=harness(true,true);await tick();await s.click('开始使用');
    s.vision.onPresence({state:'present',target:{x:.4,y:.5,size:.25}});await tick();
    assert.deepEqual(events(s),['open','seen']);
    assert.equal('base_follow' in payloads(s)[0],false);assert.equal('captured_at_ms' in payloads(s)[1],false);
    await s.click('开始汇报');await s.click('明天');await tick();
    assert.deepEqual(events(s),['open','seen','activate','report']);
    s.resolveAgenda();await tick();assert.equal(s.elements.headline.textContent,'第一项');
    if(reason==='hidden'){s.document.hidden=true;await s.document.fire('visibilitychange');}
    else s.vision.onPresence({state:reason,target:null});
    await new Promise(resolve=>setTimeout(resolve,45));
    assert.equal(events(s).at(-1),reason==='hidden'?'close':reason);
    assert.ok(!events(s).includes('card'),'a stale timer cannot turn a card after interruption');
    assert.equal(s.elements.dateLine.textContent,'');
    assert.equal(s.elements.nextEvent.children.length,0);
    assert.ok(!s.elements.headline.textContent.includes('第一项'));
  }
  const once=harness(true,true,false,true);await tick();await once.click('开始使用');
  const face={state:'present',target:{x:.4,y:.5,size:.25}},away={state:'absent',target:null};
  const hand=harness(false,false,false,true);
  const uploads=h=>h.requests.filter(r=>r.url.includes('/transcriptions?')).length;
  const out=harness(true,'orin',false,true);await tick();await out.click('开始使用');
  out.vision.onPresence(face);await tick();
  assert.equal(out.plays.length,0,'a person entering cannot trigger an audible disclosure');
  await out.click('开始汇报');await out.click('明天');await tick();
  out.resolveAgenda();await tick();await tick();
  assert.equal(out.elements.headline.textContent,'第一项');
  assert.equal(out.plays[0].body.index,0);assert.ok(out.plays[0].body.card_seq);
  assert.equal(out.plays[0].body.text,undefined);
  out.speak();out.silence();await tick();
  assert.equal(uploads(out),0,'ignore the sound of our own external voice');
  out.vision.onPresence(away);await out.advance(8100,250,true);
  assert.equal(out.elements.companion.dataset.folded,true);
  assert.equal(out.elements.headline.textContent,'第一项','do not turn a card on a timer while playing');
  assert.equal(out.plays[0].signal.aborted,false,'face loss must not cancel playback');
  out.plays[0].finish('done');await tick();await out.advance(420);await tick();
  assert.equal(out.elements.headline.textContent,'第二项');
  assert.equal(out.plays[1].body.index,1);
  out.vision.onPresence(face);await tick();
  out.plays[1].finish('done');await tick();await out.advance(420);
  assert.equal(out.elements.screen.dataset.phase,'listening');
  out.speak();out.silence();await tick();assert.equal(uploads(out),1,'mic resumes after speech');
  out.resolveText('今天呢');await tick();out.resolveAgenda();await tick();await tick();
  await out.click('停止播报');assert.equal(out.plays.at(-1).signal.aborted,true);
  out.plays.at(-1).finish('done');await tick();
  assert.equal(events(out).at(-1),'pause');
  await out.click('明天');await tick();out.resolveAgenda();await tick();await tick();
  out.plays.at(-1).finish('unavailable');await tick();
  assert.equal(out.elements.headline.textContent,'第一项');assert.match(out.elements.support.textContent,/外放暂不可用/);
  await out.click('下一项');await tick();
  out.vision.onPresence({state:'multiple',target:null});await tick();
  assert.equal(out.plays.at(-1).signal.aborted,true);
  assert.equal(events(out).at(-1),'multiple');
  await out.elements.endSession.fire('click');
  await tick();await hand.elements.manualMic.fire('click');await hand.click('开始使用');
  assert.ok(hand.manual);assert.equal(hand.micOpen,false,'manual mode must not open the microphone at startup');
  await hand.click('录音');assert.ok(hand.micOpen);
  hand.speak();hand.silence(4);hand.speak();await tick();
  assert.equal(uploads(hand),0);assert.equal(hand.elements.screen.dataset.phase,'recording');
  await hand.click('取消');assert.equal(hand.micOpen,false);assert.equal(uploads(hand),0);
  await hand.click('录音');hand.speak();hand.silence(4);hand.speak();await hand.click('发送');
  assert.equal(hand.micOpen,false);assert.equal(uploads(hand),1);
  hand.resolveText('明天怎么样');await tick();hand.resolveAgenda();await tick();
  assert.equal(hand.elements.screen.dataset.phase,'briefing','manual input needs no wake word');
  await hand.click('录音');hand.speak();await hand.advance(30000);
  assert.equal(hand.micOpen,false);assert.equal(uploads(hand),1,'a full clip must wait for confirmation');
  await hand.click('取消');assert.equal(hand.elements.screen.dataset.phase,'briefing');
  await hand.click('录音');hand.speak();await hand.advance(30000);await hand.click('发送');
  assert.equal(uploads(hand),2);hand.resolveText('今天呢');await tick();hand.resolveAgenda();await tick();
  await hand.elements.autoMic.fire('click');assert.ok(hand.micOpen);assert.equal(hand.manual,false);
  await hand.elements.manualMic.fire('click');assert.equal(hand.micOpen,false);
  await hand.click('录音');hand.speak();hand.document.hidden=true;await hand.document.fire('visibilitychange');
  assert.equal(hand.micOpen,false);assert.equal(uploads(hand),2);
  const privacy=harness(true,false,false,true);await tick();await privacy.elements.manualMic.fire('click');
  await privacy.click('开始使用');privacy.vision.onPresence(face);await privacy.click('录音');privacy.speak();
  privacy.vision.onPresence({state:'multiple',target:null});assert.equal(privacy.micOpen,false);assert.equal(uploads(privacy),0);
  assert.equal(privacy.elements.screen.dataset.phase,'uncertain');
  const unavailable=harness(false,false,false,true);await tick();await unavailable.elements.manualMic.fire('click');
  unavailable.abortAudioLoad();await unavailable.click('开始使用');await unavailable.click('录音');
  assert.equal(unavailable.elements.screen.dataset.phase,'error');
  assert.match(unavailable.elements.support.textContent,/录音模块/);assert.equal(uploads(unavailable),0);
  once.vision.onPresence(away);assert.equal(once.elements.screen.dataset.phase,'standby');
  once.vision.onPresence(face);once.vision.onPresence({state:'lost',target:null});
  assert.equal(once.elements.screen.dataset.phase,'wake','one real frame latches the session');
  await once.advance(700);await once.advance(2000,2000);
  assert.deepEqual(events(once),['open','seen','keepalive','keepalive']);
  once.speak();once.vision.onPresence(away);once.silence();await tick();
  assert.equal(once.elements.screen.dataset.phase,'transcribing','a blank frame cannot split an utterance');
  once.vision.onPresence(away);once.resolveText('您好，明天有什么安排？');await tick();
  assert.equal(once.elements.screen.dataset.phase,'reading');
  once.vision.onPresence(away);once.resolveAgenda();await tick();
  assert.equal(once.elements.headline.textContent,'第一项');
  once.vision.onPresence(away);await once.advance(20);
  assert.equal(once.elements.headline.textContent,'第二项','turn a card without seeing the face again');
  assert.equal(events(once).at(-1),'card');
  await once.click('结束');await once.advance(2200);
  assert.equal(once.elements.screen.dataset.phase,'wake');
  once.speak();once.silence();await tick();once.resolveText('你好!');await tick();
  assert.equal(once.elements.screen.dataset.phase,'listening');
  assert.equal(events(once).filter(e=>e==='report').length,1,'greeting alone does not read any calendar');
  once.speak();once.silence();await tick();once.resolveText('今天有什么安排？');await tick();
  assert.deepEqual(once.requests.filter(r=>r.url.endsWith('/companion')).map(r=>JSON.parse(r.options.body)).filter(e=>e.event==='report').map(e=>e.day),['tomorrow','today']);
  assert.equal(events(once).filter(e=>e==='report').length,2,'another voice command works entirely off camera');
  assert.equal(events(once).filter(e=>e==='seen').length,1,'no invented positions');
  once.resolveAgenda();await tick();once.vision.onPresence(face);await tick();
  assert.equal(events(once).at(-1),'seen');assert.equal(once.elements.headline.textContent,'第一项');
  assert.equal(once.elements.greetings,1,'reacquisition never repeats the first greeting');
  await once.click('说日程');
  assert.equal(events(once).at(-1),'pause');
  assert.equal(once.elements.screen.dataset.phase,'dictating');
  await once.click('取消');assert.equal(once.elements.screen.dataset.phase,'followup');
  await once.elements.endSession.fire('click');await once.click('开始使用');
  once.vision.onPresence(away);assert.equal(once.elements.screen.dataset.phase,'standby','stop clears the latch');
  await once.elements.endSession.fire('click');

  const idle=harness(true,true,false,true);await tick();await idle.click('开始使用');
  idle.vision.onPresence(face);idle.vision.onPresence(away);
  await idle.advance(7999,250,true);assert.equal(idle.elements.screen.dataset.phase,'wake');
  idle.vision.onPresence(face);idle.vision.onPresence(away);
  await idle.advance(7999,250,true);assert.equal(idle.elements.companion.dataset.folded,false);
  await idle.advance(1,250,true);assert.equal(idle.elements.screen.dataset.phase,'standby');
  assert.equal(idle.elements.companion.dataset.folded,true);
  assert.equal(events(idle).at(-1),'lost');
  idle.speak();idle.silence();await tick();
  assert.equal(idle.requests.some(r=>r.url.includes('transcriptions')),false,'sleep does not submit new clips');
  idle.vision.onPresence(face);assert.equal(idle.elements.screen.dataset.phase,'wake');
  assert.equal(idle.elements.greetings,2,'new arrival after standby');
  idle.speak();idle.vision.onPresence(away);await idle.advance(8000,250,true);
  assert.equal(idle.elements.companion.dataset.folded,true);
  idle.silence();await tick();assert.equal(idle.elements.screen.dataset.phase,'transcribing');
  await idle.advance(10000,250,true);
  idle.resolveText('你好，明天怎么样？');await tick();await idle.advance(5000,250,true);
  assert.equal(idle.elements.screen.dataset.phase,'reading');
  assert.equal(idle.elements.companion.dataset.folded,true);
  const report=idle.requests.filter(r=>r.url.endsWith('/companion')).map(r=>JSON.parse(r.options.body)).find(r=>r.event==='report');
  assert.equal(report.day,'tomorrow');
  idle.resolveAgenda();await tick();await idle.advance(5500,250,true);
  assert.equal(idle.elements.headline.textContent,'第一项');
  await idle.advance(20);assert.equal(idle.elements.headline.textContent,'第二项');
  assert.equal(events(idle).filter(v=>v==='lost').length,1,'do not send lost during a live report');
  await idle.advance(20);await idle.advance(250,250,true);
  assert.equal(idle.elements.screen.dataset.phase,'standby');
  assert.equal(idle.elements.dateLine.textContent,'');
  await idle.elements.endSession.fire('click');

  const jitter=harness(true);await tick();await jitter.click('开始使用');jitter.vision.onPresence(face);
  jitter.heartbeats.push(new TypeError('offline'),502,503);
  for(const delay of [1000,5000,8000])await jitter.advance(delay,1000);
  assert.equal(jitter.elements.connectionDot.dataset.connected,'retry');
  assert.equal(jitter.elements.screen.dataset.phase,'wake');
  await jitter.advance(1000);
  assert.equal(jitter.elements.connectionDot.dataset.connected,'true');
  jitter.heartbeats.push(422,422);await jitter.advance(1000);await jitter.advance(18000,1000);
  assert.equal(jitter.elements.screen.dataset.phase,'wake','payload rejection is not a transport outage');
  await jitter.advance(1000);
  jitter.heartbeats.push(503,503);await jitter.advance(1000);await jitter.advance(17000,1000);
  assert.equal(jitter.elements.screen.dataset.phase,'error');assert.ok(!jitter.vision.stream);
  await jitter.advance(4000);assert.equal(jitter.elements.screen.dataset.phase,'prepare');
  assert.ok(!jitter.vision.stream,'restored connectivity must not reopen the camera');
  const denied=harness(true);await tick();await denied.click('开始使用');
  denied.heartbeats.push(401);await denied.advance(1000);
  assert.match(denied.elements.support.textContent,/口令/);assert.ok(!denied.vision.stream);
  const writes=[];
  const saved={status:'processed',id:'fixture',actions:[{action:'create',title:'讨论',status:'active'}]};
  for(const first of [true,false]){
    const received=[];
    const h=harness(false,false,false,true,(url,opts)=>{received.push(JSON.parse(opts.body).text);return saved;},
      ()=>({kind:'agenda',day:'2026-11-27'}));
    await tick();await h.click('开始使用');
    if(!first){
      h.speak();h.silence();await tick();h.resolveText('你好，明天怎么样');await tick();h.resolveAgenda();await tick();
    }
    const statement='明天我早上八點有數據結構課程上到9點40分';
    h.speak();h.silence();await tick();h.resolveText((first?'你好，':'')+statement);await tick();
    assert.deepEqual(received,[statement],'a timed statement keeps its original text regardless of prior turns');
    assert.equal(h.requests.filter(r=>r.url.endsWith('/agenda-intent')).length,0);
    assert.match(h.elements.headline.textContent,/已记入/);
  }
  for(const sim of [false,true]){
    const turns=harness(false,sim,false,true,()=>saved,()=>({kind:'clarify'}));
    await tick();await turns.click('开始使用');
    const say=async text=>{turns.speak();turns.silence();await tick();turns.resolveText(text);await tick();};
    await say('您好。');
    assert.equal(turns.elements.screen.dataset.phase,'listening');
    assert.ok(!turns.requests.some(r=>r.url.includes('agenda')||r.url.includes('requests')));
    await say('今天有什么安排？');turns.resolveAgenda();await tick();
    if(sim){await turns.advance(20);await turns.advance(20);assert.equal(turns.elements.screen.dataset.phase,'listening');}
    await say('明晚6点到8点20 我有一节大学物理');
    assert.match(turns.elements.headline.textContent,/已记入/);
    await say('那明天呢？');turns.resolveAgenda();await tick();
    assert.equal(turns.elements.screen.dataset.phase,'briefing');
    await say('结束对话');
    assert.equal(turns.elements.screen.dataset.phase,'complete');
    assert.equal(turns.requests.filter(r=>r.url.endsWith('/requests')).length,1);
    if(sim)assert.equal(events(turns).filter(k=>k==='activate').length,1);
  }
  let decision;
  const modelRead=harness(true,false,false,true,()=>saved,()=>new Promise(done=>{decision=done;}));
  await tick();await modelRead.click('开始使用');modelRead.vision.onPresence(face);
  await modelRead.click('说日程');modelRead.speak();modelRead.silence();await tick();
  modelRead.resolveText('下周一我忙不忙');await tick();
  modelRead.vision.onPresence(away);await modelRead.advance(8100,250,true);
  assert.equal(modelRead.elements.screen.dataset.phase,'understanding');
  assert.equal(modelRead.elements.companion.dataset.folded,true);
  modelRead.vision.onPresence(face);
  assert.equal(modelRead.elements.companion.dataset.folded,false);
  assert.equal(modelRead.elements.screen.dataset.phase,'understanding');
  assert.equal(modelRead.elements.greetings,1);
  decision({kind:'agenda',day:'2026-11-27'});await tick();
  assert.match(modelRead.requests.at(-1).url,/agenda\?day=2026-11-27/);
  modelRead.resolveAgenda();await tick();
  assert.equal(modelRead.elements.screen.dataset.phase,'briefing');
  assert.ok(!modelRead.requests.some(r=>r.url.includes('/requests')));
  await modelRead.elements.endSession.fire('click');
  for(const decision of [{kind:'clarify'},{kind:'unavailable'},{kind:'agenda',day:'untrusted'}]){
    const read=harness(false,false,false,true,()=>saved,()=>decision);
    await tick();await read.click('开始使用');read.speak();read.silence();await tick();
    read.resolveText('你好，帮我看看哪天有空');await tick();
    assert.equal(read.elements.screen.dataset.phase,'followup');
    assert.ok(!read.requests.some(r=>r.url.includes('/requests')||r.url.includes('/agenda?')));
    await read.advance(7000,250,true);assert.equal(read.elements.screen.dataset.phase,'followup','camera off ignores absence');
    await read.click('核对原话');
    assert.equal(read.elements.queryText.value,'帮我看看哪天有空');
    read.elements.queryText.value='明天怎么样';
    const edited=read.elements.textForm.fire('submit');await tick();
    const params=new URL(read.requests.at(-1).url,'https://example.test').searchParams;
    assert.equal(params.get('day'),'tomorrow');
    const original=JSON.parse(read.requests.find(r=>r.url.endsWith('agenda-intent')).options.body);
    assert.equal(params.get('recorded_at'),original.recorded_at);
    read.resolveAgenda();await edited;assert.equal(read.elements.screen.dataset.phase,'briefing');
    assert.ok(!read.requests.some(r=>r.url.includes('/requests')));
  }
  const slowWrite=harness(true,false,false,true,()=>new Promise(done=>{decision=done;}),()=>({kind:'clarify'}));
  await tick();await slowWrite.click('开始使用');slowWrite.vision.onPresence(face);
  await slowWrite.click('说日程');slowWrite.speak();slowWrite.silence();await tick();
  slowWrite.resolveText('明天14:00到15:00小组讨论');await tick();
  assert.equal(slowWrite.requests.filter(r=>r.url.includes('agenda-intent')).length,0);
  slowWrite.vision.onPresence(away);await slowWrite.advance(8000,250,true);
  assert.equal(slowWrite.elements.companion.dataset.folded,true);
  decision(saved);await tick();await slowWrite.advance(250,250,true);
  assert.match(slowWrite.elements.headline.textContent,/已记入/);
  await slowWrite.advance(5000,250,true);assert.equal(slowWrite.elements.screen.dataset.phase,'standby');
  assert.equal(slowWrite.requests.filter(r=>r.url.endsWith('/requests')).length,1);
  assert.equal(slowWrite.elements.transcript.hidden,true);
  const input=harness(true,false,false,true,(url,options)=>{
    writes.push(JSON.parse(options.body));return saved;
  });
  await tick();await input.click('开始使用');input.vision.onPresence(face);
  input.speak();input.silence();await tick();input.resolveText('明天 14:30 讨论');await tick();
  assert.equal(writes.length,0,'an unaddressed phrase cannot write');
  assert.equal(input.elements.transcript.hidden,true,'private words stay off the wake screen');
  assert.match(input.elements.support.textContent,/还没提交/);
  await input.click('核对原话');assert.equal(input.elements.queryText.value,'明天 14:30 讨论');
  await input.elements.closeText.fire('click');assert.equal(writes.length,0);
  await input.click('核对原话');input.elements.queryText.value='明天 14:30 讨论，持续半小时';
  await input.elements.textForm.fire('submit');
  assert.equal(writes[0].text,'明天 14:30 讨论，持续半小时');
  assert.equal(writes[0].recorded_at,new URL(input.requests.find(r=>r.url.includes('transcriptions?')).url,'https://example.test').searchParams.get('recorded_at'));
  assert.match(input.elements.headline.textContent,/记入 Meridian/);
  assert.ok(!input.elements.diagnostics.textContent.includes('讨论'));
  await input.elements.endSession.fire('click');await input.click('开始使用');input.vision.onPresence(face);input.vision.onPresence(away);
  await input.click('说日程');assert.equal(input.elements.level.hidden,false);
  input.speak();input.silence();await tick();input.resolveText('明天安排 14:30 到 15:00 讨论');await tick();
  assert.equal(writes[1].text,'明天安排 14:30 到 15:00 讨论');
  assert.equal(input.requests.filter(r=>r.url.includes('/agenda')).length,0);
  const lost=harness(false,false,false,true,(url,options)=>{
    if(options.method==='POST')throw new TypeError('lost reply');
    assert.match(url,/receipts/);return saved;
  });
  await tick();await lost.click('开始使用');lost.speak();lost.silence();await tick();
  lost.resolveText('你好，Meridian，明天 14:30 开会，持续 1 小时。');await tick();
  const submitted=lost.requests.filter(r=>r.url.endsWith('/requests'));
  assert.equal(submitted.length,1);const post=JSON.parse(submitted[0].options.body);
  assert.equal(post.text,'明天 14:30 开会，持续 1 小时');
  assert.equal(lost.requests.at(-1).url,'/api/web-node/receipts/'+post.request_id);
  assert.match(lost.elements.headline.textContent,/已记入/);
  const pendingResponses=[
    {id:'example',status:'queued'},{id:'example',status:'processing',actions:[]},
    {...saved,id:'example',status:'processing'},saved
  ];
  const turn=harness(false,false,false,true,()=>pendingResponses.shift());
  await tick();await turn.click('开始使用');await turn.click('说日程');
  turn.speak();turn.silence();await tick();
  assert.equal(turn.elements.headline.textContent,'听到了。');
  turn.resolveText('明天 14:30 开会，持续半小时');await tick();
  assert.equal(turn.elements.headline.textContent,'收到。');
  assert.match(turn.elements.stage.textContent,/排队/);
  await turn.advance(300);assert.match(turn.elements.stage.textContent,/理解/);
  await turn.advance(3300,500,true);
  assert.equal(turn.elements.screen.dataset.phase,'understanding');
  assert.ok(turn.requests.some(r=>r.url.includes('/agenda?day=')));
  assert.ok(!turn.elements.headline.textContent.includes('已记入'),'never invent a write based on duration');
  await turn.advance(500);
  assert.equal(turn.elements.screen.dataset.phase,'understanding');
  assert.match(turn.elements.headline.textContent,/已记入/,'show the real action before the model finishes');
  turn.resolveAgenda();await tick();
  assert.match(turn.elements.headline.textContent,/已记入/,'a late preview must not overwrite the confirmed action');
  await turn.advance(750);
  assert.equal(turn.elements.screen.dataset.phase,'followup');
  const stopWait=harness(false,false,false,true,()=>({id:'example',status:'processing',actions:[]}));
  await tick();await stopWait.click('开始使用');await stopWait.click('说日程');
  stopWait.speak();stopWait.silence();await tick();stopWait.resolveText('明天 14:30 测试，持续半小时');await tick();
  await stopWait.advance(3200,500,true);await stopWait.click('停止等待');
  stopWait.resolveAgenda();await tick();assert.equal(stopWait.elements.screen.dataset.phase,'followup');
  assert.ok(!stopWait.elements.headline.textContent.includes('已记入'));
  const ttl=harness(false,false,false,true);await tick();await ttl.click('开始使用');
  assert.equal(ttl.elements.support.textContent,'说「你好」或「您好」开始。');
  ttl.speak();ttl.silence();await tick();ttl.resolveText('未确认输入');await tick();await ttl.advance(45000);
  assert.ok(!ttl.elements.actions.children.some(b=>b.textContent==='核对原话'));
  const display=harness();await tick();display.enableDisplay();
  const toggle=display.elements.toggleDisplay;
  await toggle.fire('click');assert.equal(display.elements.screen.dataset.immersive,'true');
  assert.match(display.elements.displayHint.textContent,/主屏幕/);
  await toggle.fire('click');assert.equal(display.elements.screen.dataset.immersive,'false');
  display.document.documentElement.requestFullscreen=async()=>{display.document.fullscreenElement=display.document.documentElement;};
  display.document.exitFullscreen=async()=>{display.document.fullscreenElement=null;};
  await toggle.fire('click');assert.equal(display.elements.displayHint.hidden,true);
  assert.ok(display.document.fullscreenElement);await toggle.fire('click');assert.equal(display.document.fullscreenElement,null);
  await toggle.fire('click');display.document.fullscreenElement=null;await display.document.fire('fullscreenchange');
  assert.equal(display.elements.screen.dataset.immersive,'false');
  console.log('Web Node runtime: fullscreen, voice entry, recovery, receipt, one-sight interaction, motion, jitter and privacy checks passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
