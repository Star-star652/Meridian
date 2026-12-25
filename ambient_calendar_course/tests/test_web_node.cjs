/* Pure rules and the shipped detector. No browser/device/model service. */
const assert=require('node:assert/strict');
const fs=require('node:fs');const vm=require('node:vm');const path=require('node:path');
const {Presence,SpeechGate,DEFAULT_WAKE,wakePhrase,wake,shortcut,preferCalendarTools,receipt,previewDay}=require('../ambient_calendar/static/web-node/core.js');
assert.equal(previewDay('明天讨论','2026-12-31T15:59:59Z','Asia/Shanghai').day,'2027-01-01');
assert.equal(previewDay('明天讨论','2026-12-31T16:00:01Z','Asia/Shanghai').day,'2027-01-02');
assert.equal(previewDay('把今天的课改到明天','2026-12-31T15:59:59Z','Asia/Shanghai'),null);
assert.equal(previewDay('大后天去开会','2026-12-31T15:59:59Z','Asia/Shanghai'),null);
assert.equal(wakePhrase('你好，Meridian'),DEFAULT_WAKE);
assert.equal(wakePhrase('你好，小明'),'你好，小明');
for(const configured of [undefined,'你好，Meridian','你好 / 您好','你好/您好']){
  for(const word of ['你好','您好']){
    assert.deepEqual(wake(word+'!',configured),{matched:true,rest:''});
    assert.deepEqual(wake(word+'明天有什么安排？',configured),{matched:true,rest:'明天有什么安排'});
    assert.deepEqual(wake(word+',明天 14:30 开会。',configured),{matched:true,rest:'明天 14:30 开会'});
    assert.deepEqual(wake(word+'，Meridian，今天有什么安排？',configured),{matched:true,rest:'今天有什么安排'});
    assert.equal(wake('他说'+word,configured).matched,false);
    assert.equal(wake(word+'，明天有什么安排？','你好，小明').matched,false);
  }
}
for(const text of ['你好像明天有课','你好好休息','您好像忘了'])assert.equal(wake(text).matched,false);
assert.deepEqual(wake('你好，小明，明天有什么安排？','你好，小明'),{matched:true,rest:'明天有什么安排'});
assert.deepEqual(wake('你好，Meridian！明天有什么安排？','你好，Meridian'),{matched:true,rest:'明天有什么安排'});
assert.equal(wake('他说你好Meridian','你好Meridian').matched,false);
assert.equal(shortcut('请告诉我明天有什么安排？'),'tomorrow');
assert.equal(shortcut('明天怎么样？'),'tomorrow');
assert.equal(shortcut('明天怎麼樣？'),'tomorrow');
assert.equal(shortcut('明天咋样呢？'),'tomorrow');
assert.equal(shortcut('今天日程怎么样？'),'today');
assert.equal(shortcut('我今天下面要干什么？'),'today');
assert.equal(shortcut('明天有什么事情要做？'),'tomorrow');
assert.equal(shortcut("What's on my calendar today?"),'today');
assert.equal(shortcut("What do I have tomorrow?"),'tomorrow');
assert.equal(shortcut('What do I have tomorrow at 3?'),null);
assert.equal(shortcut('明天我要做什么，帮我加一场会议'),null);
assert.equal(shortcut('明天我要做实验'),null);
assert.equal(shortcut('那明天的天气怎么样？'),null);
assert.equal(shortcut('把明天改到后天怎么样'),null);
assert.equal(shortcut('明天怎么样，顺便加个组会'),null);
assert.equal(preferCalendarTools('明儿有时间不'),false);
assert.equal(preferCalendarTools('明天上午十点忙不忙'),false);
for(const q of ['明天我早上八點有數據結構課程上到9點40分','明天我早上八点有数据结构课程上到9点40分','明天早上 ８ 點到 ９ 點有課','明天早上八点有几何课上到九点']){
  assert.equal(shortcut(q),null);assert.equal(preferCalendarTools(q),true,q);
}
for(const q of ['明天早上八點有課嗎','明天早上八點有沒有課','明天早上八點有什麼','明天早上八點是否有課','我明天八点的课几点结束','明天我八点有空吗','明天我早上八點有課？']){
  assert.equal(preferCalendarTools(q),false,q);
}
assert.equal(preferCalendarTools('明天下午两点半到三点，安排一次小组讨论'),true);
assert.equal(preferCalendarTools('明天上午有高数，十点开始'),true);
assert.equal(preferCalendarTools('明天要上大学物理'),true);
assert.equal(preferCalendarTools('明天要上大学物理吗'),false);
assert.equal(preferCalendarTools('后天10:00到11:00开会'),true);
assert.equal(preferCalendarTools('帮我把明天的会推迟一小时'),true);
assert.equal(shortcut('把明天的日程取消'),null);
assert.equal(shortcut('今天和明天的日程'),null);
assert.equal(shortcut('明天下午安排 14:30 到 15:30 讨论'),null);
assert.equal(shortcut('请帮我安排明天的日程'),null);
assert.equal(shortcut('明天有哪些安排？'),'tomorrow');
assert.equal(shortcut('请问我明天都有什么事？'),'tomorrow');
assert.equal(shortcut('帮我汇报一下我的日程。'),'today');
assert.equal(shortcut('帮我看一下后天的行程。'),'day_after_tomorrow');
assert.equal(shortcut('安排一次会议'),null);
assert.equal(shortcut('帮我安排今天的日程'),null);
assert.equal(shortcut('看看明天的安排，再加个讨论'),null);
assert.equal(shortcut('明天下午有什么安排？'),null);
assert.equal(wake('你好，Meridian，明天 14:30–15:30 讨论 A/B 方案。','你好，Meridian').rest,'明天 14:30–15:30 讨论 A/B 方案');
assert.match(receipt({status:'processed',result:'完成',actions:[]}).title,/没有变更/);
assert.match(receipt({status:'processed',actions:[{action:'create',status:'needs_clarification'}]}).title,/确认时间/);
assert.match(receipt({status:'processed',actions:[{action:'existing'}]}).title,/已存在/);
assert.match(receipt({status:'processed',actions:[{action:'cancel'}]}).title,/取消/);
assert.match(receipt({status:'processed'}).title,/未确认/);
const presence=new Presence(),face={x:.5,y:.5,size:.2};
assert.equal(presence.update([face],0).state,'present','a single strong detection wakes the session');
presence.update([face],500);assert.equal(presence.update([face],1000).state,'present');
assert.equal(presence.update([],1100).state,'lost');
assert.equal(presence.update([],1150).target,null,'never extrapolate a missing position');
assert.equal(presence.update([face],1190).state,'present','a short dropout can resume tracking');
assert.equal(presence.update([face,{...face,x:.8}],1200).state,'multiple');
assert.equal(presence.update([face],1300).state,'acquiring');
assert.equal(presence.update([],3000).state,'absent');
assert.equal(presence.update([face],3100).state,'acquiring');
assert.equal(presence.update([face],3350).state,'present');
presence.reset();assert.equal(presence.update([face],3500).state,'present');
let clips=[];const gate=new SpeechGate(clip=>{clips.push(clip);gate.set(false);});
gate.set(true,'wake');const speech=new Float32Array(16000).fill(.1);
for(let i=0;i<29;i++)gate.push(speech,Date.UTC(2026,10,26)+i*1000,16000);
assert.equal(clips.length,0);
gate.push(speech,Date.UTC(2026,10,26)+29000,16000);
assert.equal(clips.length,1);assert.equal(clips[0].samples.length,30*16000);
gate.set(true,'query');gate.push(new Float32Array(3200).fill(.1),0,16000);gate.flush();assert.equal(clips.length,1,'short noises are not utterances');
gate.set(true,'query');gate.push(speech,0,16000);gate.push(new Float32Array(38400),1000,16000);assert.equal(clips.length,1);
gate.push(speech,3400,16000);gate.push(new Float32Array(40000),4400,16000);assert.equal(clips.length,2);
assert.equal(clips[1].samples.length,4.65*16000);
gate.set(true,'query');gate.push(speech,0,16000);assert.equal(gate.flush(),true);assert.equal(clips.length,3);
gate.set(false);gate.push(speech,0,16000);assert.equal(gate.count,0,'processing never buffers a backlog');
assert.deepEqual(wake('你好,Miridian,明天有什么安排?','你好，Meridian'),{matched:true,rest:'明天有什么安排'});
assert.equal(wake('你好,Miridian,明天有什么安排?','你好，小明').matched,false);
assert.equal(wake('Miridian,明天有什么安排?','你好，Meridian').matched,false);
const vendor=path.join(__dirname,'../ambient_calendar/static/web-node/vendor');
const context={};vm.runInNewContext(fs.readFileSync(path.join(vendor,'pico.js'),'utf8'),context);
const classify=context.pico.unpack_cascade(new Int8Array(fs.readFileSync(path.join(vendor,'facefinder'))));
const detections=context.pico.run_cascade({pixels:new Uint8Array(320*240),nrows:240,ncols:320,ldim:320},classify,{shiftfactor:.12,minsize:40,maxsize:240,scalefactor:1.15});
assert.equal(detections.length,0,'blank image is not a face');
// Exercise the shipped sampling path on synthetic frames in both orientations.
context.window=context;context.MeridianWebCore={Presence};
vm.runInNewContext(fs.readFileSync(path.join(vendor,'../vision.js'),'utf8'),context);
for(const [w,h] of [[640,480],[480,640]]){
  const states=[],video={videoWidth:w,videoHeight:h,readyState:3,currentTime:0};
  const vision=new context.MeridianVision(video,frame=>states.push(frame));
  vision.canvas={};vision.classify=classify;
  vision.context={drawImage(){},getImageData:(_x,_y,width,height)=>({data:new Uint8Array(width*height*4)})};
  const original=context.pico.run_cascade;
  vision.sample(0);assert.equal(states.at(-1).state,'absent');
  assert.equal(Math.min(vision.canvas.width,vision.canvas.height),320);
  let fallback=0,step=0;
  context.pico.run_cascade=(image,model,options)=>{
    const center=[image.nrows/2,image.ncols/2,80,60];
    if(options.shiftfactor<.1){fallback++;return step===2?[center]:[];}
    if(step===3)return [center,[45,45,48,65]];
    return step===1?[center]:[];
  };
  step=1;video.currentTime++;vision.sample(250);assert.equal(states.at(-1).state,'present');
  vision.sample(400);assert.equal(states.length,2,'a frozen image is not a new frame');
  step=2;video.currentTime++;vision.sample(500);assert.equal(fallback,1);
  assert.equal(states.at(-1).state,'present');assert.ok(Math.abs(states.at(-1).target.x-.5)<.01);
  step=3;video.currentTime++;vision.sample(750);assert.equal(states.at(-1).state,'multiple');
  assert.equal(fallback,1,'the secondary pass cannot mask a second person');
  context.pico.run_cascade=original;
}
console.log('Web Node: wake, presence, bounded audio, no backlog and shipped detector checks passed.');

(async()=>{
  Object.assign(context,{WebAssembly,DecompressionStream,clearTimeout});
  const makeFrame=()=>({getContext:()=>({drawImage(){}})});
  context.document={createElement:makeFrame};
  const video={videoWidth:480,videoHeight:640,currentTime:0,readyState:4};
  const frames=[],times=[],vision=new context.MeridianVision(video,(frame,stamp)=>frames.push([frame,stamp]));
  vision.canvas=makeFrame();vision.context=vision.canvas.getContext();vision.stream={getTracks:()=>[]};
  const signal=new AbortController().signal;
  await vision.upgrade(0,signal,async()=>{throw Error('unavailable');});
  assert.equal(vision.engine,'pico.js');
  let rescues=0,released=0;
  vision.picoFaces=()=>{rescues++;return [];};
  const box={boundingBox:{originX:32,originY:55,width:96,height:96}};
  const results=[[box],[box,box],[],[box],[],[]];
  const detector={close:()=>released++,detectForVideo(frame,stamp){
    times.push(stamp);
    if(!results.length)throw Error('lost context');
    return {detections:results.shift()};
  }};
  await vision.upgrade(0,signal,async()=>detector);
  assert.equal(vision.engine,'MediaPipe');
  const sample=stamp=>{video.currentTime++;vision.sample(stamp);return frames.at(-1)[0];};
  assert.equal(sample(10).target.x,.25);
  assert.equal(sample(260).state,'multiple');
  assert.equal(sample(510).state,'acquiring');
  assert.equal(frames.at(-1)[1],510,'the square pass must not refresh the timestamp');
  assert.equal(rescues,0);
  assert.equal(sample(760).target,null);
  assert.deepEqual(times,[10,260,510,511,760,761]);
  assert.equal(rescues,1);
  sample(1010);
  assert.equal(vision.engine,'pico.js');assert.equal(rescues,2);assert.equal(released,1);
  const pending=vision.upgrade(0,signal,async()=>detector);
  vision.stop();await pending;
  assert.equal(vision.engine,null);assert.equal(released,2,'ignore a late load after stop');
  const cameras=[
    {kind:'videoinput',deviceId:'phone',label:'iPhone Camera'},
    {kind:'videoinput',deviceId:'mac',label:'FaceTime HD 摄像头（内建）'},
    {kind:'audioinput',deviceId:'default',label:'Default - MacBook Pro Microphone'},
    {kind:'audioinput',deviceId:'mic',label:'MacBook Pro 麦克风'}
  ];
  let listed=cameras;const requests=[],stopped=[];
  const nav={platform:'MacIntel',mediaDevices:{
    async enumerateDevices(){return listed;},
    async getUserMedia(query){
      requests.push(query);
      const deviceId=(query.video||query.audio).deviceId?.exact||'phone';
      if(deviceId==='unplugged')throw new DOMException('gone','OverconstrainedError');
      listed=cameras;
      return {getTracks:()=>[{label:cameras.find(d=>d.deviceId===deviceId).label,getSettings:()=>({deviceId}),stop:()=>stopped.push(deviceId)}]};
    }
  }};
  const world={navigator:nav,DOMException};
  vm.runInNewContext(fs.readFileSync(path.join(vendor,'../core.js'),'utf8'),world);
  const {openInput}=world.MeridianWebCore;
  await openInput('videoinput','',{});
  await openInput('audioinput','',{});
  assert.equal(requests[0].video.deviceId.exact,'mac');
  assert.equal(requests[1].audio.deviceId.exact,'mic');
  await openInput('videoinput','phone',{});
  assert.equal(requests[2].video.deviceId.exact,'phone');
  await assert.rejects(openInput('videoinput','unplugged',{}),/编号不可用.*使用 Mac 内建摄像头/);
  assert.equal(requests.length,4,'a missing camera never falls back to another one');
  listed=[];
  const stream=await openInput('videoinput','',{});
  assert.deepEqual(stopped,['phone'],'first consent track closed before processing');
  assert.equal(stream.getTracks()[0].getSettings().deviceId,'mac');
  const {openCamera,MAC_CAMERA}=world.MeridianWebCore;
  const capture=nav.mediaDevices.getUserMedia;
  nav.mediaDevices.getUserMedia=async query=>{
    if(query.video.frameRate.max<30)throw Object.assign(new Error(),{name:'OverconstrainedError',constraint:'frameRate'});
    return capture(query);
  };
  await openCamera(MAC_CAMERA);
  assert.equal(requests.at(-1).video.deviceId.exact,'mac');
  assert.equal(requests.at(-1).video.frameRate.max,undefined);
  assert.equal(requests.at(-1).audio,false);
  listed=[{...cameras[1],deviceId:'expired'}];
  nav.mediaDevices.getUserMedia=async query=>{
    if(query.video.deviceId.exact==='expired'){listed=cameras;throw new DOMException('changed','NotFoundError');}
    return capture(query);
  };
  assert.equal((await openCamera(MAC_CAMERA)).getTracks()[0].label,cameras[1].label);
  nav.mediaDevices.getUserMedia=async()=>capture({video:{deviceId:{exact:'phone'}}});
  await assert.rejects(openCamera(MAC_CAMERA),/没有提供 Mac 内建摄像头/);
  assert.equal(stopped.at(-1),'phone');
  nav.mediaDevices.getUserMedia=async()=>{throw new DOMException('denied','NotAllowedError');};
  await assert.rejects(openCamera(MAC_CAMERA),/未获准使用摄像头/);
  nav.mediaDevices.getUserMedia=capture;
  nav.maxTouchPoints=5;
  await openInput('videoinput','',{facingMode:'user'});
  assert.equal(requests.at(-1).video.facingMode,'user');
  assert.equal(requests.at(-1).video.deviceId,undefined);
  console.log('Mac and mobile media device binding passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
