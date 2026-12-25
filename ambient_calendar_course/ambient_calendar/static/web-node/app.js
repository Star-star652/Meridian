/* Meridian Web Node runtime. Capture and model dispatch always require intent. */
(() => {
  'use strict';
  const {API,SpeechGate,DEFAULT_WAKE,wakePhrase,wake,normalize,shortcut,preferCalendarTools,previewDay,committed,receipt}=window.MeridianWebCore;
  const $=id=>document.getElementById(id);
  // Link-scoped. Never replace the operator's normal tracking preference.
  const demoMode=new URLSearchParams(window.location?.search||'').get('demo')==='1';
  let localOnly=false,offlineStart=false;
  // Mirror the same unmirrored input, centre band and return margin used by
  // BaseFollow.seen. This readout has no path to the actuator or its receipts.
  let demoSector=null,demoIntent='等待人脸';
  function showDemoIntent(target){
    const face=$('companion'),scale=face.dataset.glance==='head'?14:9;
    face.style.setProperty('--look-x',target?(target.x-.5)*scale+'px':'0px');
    face.style.setProperty('--look-y',target?(target.y-.5)*scale+'px':'0px');
    const before=demoIntent;
    if(!target){
      demoSector=null;demoIntent='等待人脸';
    }else{
      const x=target.x,side=x<.45?-1:x>.55?1:0;
      if(!side&&((demoSector===-1&&x<.475)||(demoSector===1&&x>.525))){
        demoIntent='等待稳定';
      }else{
        demoSector=side;
        demoIntent=side===1?'↻ 顺时针':side===-1?'↺ 逆时针':'居中';
      }
    }
    if(before!==demoIntent)updateConnection();
  }
  const read=(store,key,fallback)=>{try{return JSON.parse(store.getItem(key))??fallback;}catch{return fallback;}};
  const save=(store,key,value)=>{try{store.setItem(key,JSON.stringify(value));}catch{}};
  const uuid=()=>crypto.randomUUID?crypto.randomUUID():'10000000-1000-4000-8000-100000000000'.replace(/[018]/g,c=>(c^crypto.getRandomValues(new Uint8Array(1))[0]&15>>c/4).toString(16));
  const prefs={name:'iPad',camera:true,baseFollow:true,microphone:true,output:null,speech:null,calendar:null,assistant:null,...read(localStorage,'meridian.web.preferences',{})};
  prefs.phrase=wakePhrase(prefs.phrase);
  let deviceId=read(localStorage,'meridian.web.id',null);if(!deviceId){deviceId=uuid();save(localStorage,'meridian.web.id',deviceId);}
  const api=new API(read(sessionStorage,'meridian.web.token',''));
  let manual=read(localStorage,'meridian.web.manual',false)===true,take=null,switching=false;
  const character=window.MeridianCharacter.mount($('companion'));
  const state={phase:'prepare',running:false,starting:false,busy:false,awake:false,intent:false,presence:'absent',target:null,
    connected:false,config:null,error:'',transcript:'',anchor:null,agenda:null,index:0,run:0,operation:0,speaking:false,lastRequest:null};
  let capture=null,captureAbort=null,operationAbort=null,wakeLock=null,lastLevel=0,stageStarted=performance.now(),pending=null;
  let simulation=null,turnTimer=null,wakeTimer=null,cardVersion=0,closing=Promise.resolve(),lastFrame=0;
  // The camera can use a companion session without changing agenda or audio routing.
  let cameraClient=null,baseState='off',lastFollow=null;
  let heartbeatAbort=null,reconnectTimer=null,simulationError=null,firstMiss=0;
  let missed=null,missedTimer=null,editAnchor=null,reviewQuestion=null;
  const absenceMs=8000;
  let lastFace=0,foldedAway=false,cardPending=false,externalAudio=null;
  const link={failures:0,last_failure:null,recoveries:0};
  function loseSimulation(client,error){
    if(cameraClient!==client)return;
    if(client===simulation)simulationError=error.status||error.code||'simulation';
    if(client.baseFollow)baseState='disconnected';
    if(client.output==='orin')stopSpeaking();
    closeSimulation();updateConnection();
  }
  function startSimulation(camera,follow=false){
    const paired=['simulation','orin'].includes(prefs.output);
    const client=new window.MeridianCompanion(api,deviceId,uuid(),camera,$('companion'),error=>{
      if(error.name!=='AbortError')loseSimulation(client,error);
    },paired?prefs.output:'simulation',{baseFollow:follow,heartbeatStatus:!!state.config?.capabilities?.follow_receipt,onBaseState:value=>{
      if(cameraClient===client){baseState=value;updateConnection();}
    }});
    cameraClient=client;
    simulation=paired?client:null;
    return client.open().catch(error=>loseSimulation(client,error));
  }
  function closeSimulation(){
    if(cameraClient){
      if(cameraClient.baseFollow)lastFollow=followDetails(cameraClient);
      finder?.stop();closing=cameraClient.interrupt('close');cameraClient=simulation=null;
    }
  }
  function followDetails(client){
    return {detector:vision.engine,policy:client.policySource,state:client.policyState,policy_ms:client.policyMs,
      receiver_online:client.receiverOnline,phone:client.health(),node:client.follow};
  }
  function forgetMiss(){
    clearTimeout(missedTimer);missed=null;
  }
  function offerReview(text,anchor){
    // No passive transcript on the public screen, in storage or in the
    // calendar queue. Keep only the latest clip for an explicit review.
    forgetMiss();missed={text,anchor};
    setPhase('wake','未匹配启动语句，这句话还没提交。');
    missedTimer=setTimeout(()=>{
      missed=null;
      if(state.phase==='wake'&&!$('textDialog').open)setPhase('wake');
    },45000);
  }
  function clearPrivate(){
    discardTake();
    forgetMiss();editAnchor=null;reviewQuestion=null;
    state.intent=false;state.agenda=null;state.transcript='';state.anchor=null;
    $('queryText').value='';$('selectedDate').value='';$('eventTime').textContent='';$('dateLine').textContent='';$('nextEvent').replaceChildren();
    for(const dialog of [$('textDialog'),$('dateDialog')])if(dialog.open)dialog.close();
  }
  const gate=new SpeechGate(segment=>handleSegment(segment));
  const vision=new window.MeridianVision($('camera'),onPresence,error=>{
    finder?.close();
    if(state.running&&state.awake){onPresence({state:'disabled',target:null});paint();return;}
    stop('suspended');setPhase('error',error.message);
  });
  const finder=window.MeridianFinder&&$('shareFinder')?new window.MeridianFinder(
    api,$('shareFinder'),deviceId,()=>cameraClient?.identity?.run_id??null,
    ()=>!demoMode&&state.running&&!state.starting&&state.connected&&prefs.camera&&!!vision.stream&&!document.hidden&&navigator.onLine!==false
  ):null;
  function updateCharacter(){
    character.setFolded(foldedAway||['prepare','standby','complete','suspended','connecting'].includes(state.phase));
  }
  function checkAbsence(){
    if(!canInteract()||!prefs.camera||!vision.stream||state.presence==='multiple')return;
    const now=performance.now();
    if(now-lastFace<absenceMs)return;
    // The logo can sleep immediately. Let the current recording, request,
    // dialog or report finish before closing the interaction.
    if(!foldedAway){foldedAway=true;updateCharacter();}
    if(take||gate.count||state.busy||processing()||state.speaking||cardPending||turnTimer!=null||
       $('textDialog').open||$('dateDialog').open)return;
    if((missed||['listening','dictating','briefing','followup','error'].includes(state.phase))&&now-stageStarted<5000){
      updateGate();return; // Allow a new listening prompt or delayed result time on screen.
    }
    state.awake=false;
    cameraClient?.interrupt('lost');
    clearPrivate();vision.tracker?.reset();setPhase('standby');
  }
  function onPresence(presence,capturedAt){
    lastFrame=performance.now();
    if(!state.running)return;
    state.presence=presence.state;state.target=presence.target;
    const found=presence.state==='present'&&!!presence.target;
    const first=found&&!state.awake;
    if(found||presence.state==='acquiring')lastFace=lastFrame;
    if((found||presence.state==='disabled')&&foldedAway){
      foldedAway=false;updateCharacter();updateGate();
    }
    if(first){
      state.awake=true; // Remember a sighting while permission or open is pending.
      character.greet?.();
      if(state.starting)character.setFolded(false);
    }
    if(state.starting)return;
    if(demoMode){
      const visible=found&&vision.stream&&!document.hidden;
      if(visible&&cameraClient)cameraClient.acquired=true;
      showDemoIntent(visible?presence.target:null);
    }
    finder?.frame(vision.canvas,presence,capturedAt);
    // A positive multi-person detection retains the privacy stop. A blank
    // frame is never treated as evidence of another person.
    if(presence.state==='multiple'){
      if(state.phase!=='uncertain'){
        if(state.awake)cameraClient?.interrupt('multiple');
        cancelOperation();stopSpeaking();clearPrivate();setPhase('uncertain');
      }
      return;
    }
    if(state.awake){
      if(first||state.phase==='uncertain')setPhase('wake');
      // Stop following immediately. A single missed frame cannot end a turn.
      if(demoMode)return;
      if(found&&state.phase!=='complete'&&vision.stream&&!document.hidden)cameraClient?.seen(presence.target,capturedAt);
      else cameraClient?.hold();
      return;
    }
    const next=presence.state==='acquiring'?'attention':'standby';
    if(state.phase!==next)setPhase(next);
  }

  function processing(){return ['transcribing','understanding','reading','connecting'].includes(state.phase);}
  function canInteract(){return state.running&&!state.starting&&state.awake;}
  function voicePhase(){
    // Card animations and the simulated speaker make no sound. Actual device
    // speech is muted at the input gate until the last utterance has ended.
    return ['wake','complete','listening','dictating','followup','briefing'].includes(state.phase);
  }
  function updateGate(){
    const allowed=!manual&&!!capture&&!state.busy&&!state.speaking&&canInteract()&&prefs.microphone&&!$('textDialog').open&&!$('dateDialog').open&&
      (!foldedAway||gate.count||['listening','dictating'].includes(state.phase));
    gate.set(allowed&&voicePhase(),state.intent||state.phase==='dictating'?'query':'wake');
    $('level').hidden=!capture||(!gate.enabled&&take?.status!=='recording');
  }
  function setPhase(phase,message='',resultTitle='',review=null){
    clearTimeout(wakeTimer);
    reviewQuestion=review;
    if(phase!=='understanding')pending=null;
    state.resultTitle=resultTitle;
    if(state.phase!==phase||phase==='dictating'||phase==='listening'){stageStarted=performance.now();$('elapsed').textContent='';}
    state.phase=phase;state.error=message;
    $('screen').dataset.phase=phase;
    updateCharacter();
    updateGate();paint();
  }
  function action(label,fn,primary=false){const button=document.createElement('button');button.type='button';button.textContent=label;if(primary)button.className='primary';button.addEventListener('click',()=>{Promise.resolve().then(fn).catch(fail);});$('actions').append(button);return button;}
  function recordButton(){
    action('录音',startTake,true).className='primary mic-button';
  }
  function dayChoices(){
    action('今天',()=>readDay('today'),true);action('明天',()=>readDay('tomorrow'));action('其他日期',openDate);
    if(reviewQuestion)action('核对原话',()=>openText(reviewQuestion));else action('键入',openText);
  }
  function dateLabel(value){return new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'long',day:'numeric',weekday:'short',timeZone:'UTC'}).format(new Date(value+'T12:00:00Z'));}
  function clockLabel(value){return value?new Intl.DateTimeFormat('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false,timeZone:state.agenda.timezone}).format(new Date(value)):'时间待定';}
  function paint(){
    const pushToTalk=manual&&prefs.microphone;
    $('micMode').hidden=!prefs.microphone;
    $('autoMic').setAttribute('aria-pressed',String(!manual));
    $('manualMic').setAttribute('aria-pressed',String(manual));
    $('autoMic').disabled=$('manualMic').disabled=!!take||switching||processing()||state.phase==='dictating';
    const greeting=prefs.phrase===DEFAULT_WAKE?'说「你好」或「您好」开始。':'说「'+prefs.phrase+'」开始。';
    const copy={prepare:['从这里，开始。','开启会话后，使用本机相机和麦克风。'],connecting:['正在准备。',''],standby:['我在这里。',''],attention:['你好。',''],uncertain:['先停一下。','画面里不止一张脸，等目标明确后再继续。'],wake:['准备好了。',greeting],listening:['我在听。','可以查日程，也可以记下新安排。'],followup:['我在听。',''],transcribing:['正在转写。',''],understanding:['正在理解。',''],reading:['正在查看日程。',''],complete:['待会儿见。',''],suspended:['已暂停。','返回前台后，轻触重新开始。'],error:['这一步没完成。',state.error]};
    const [title,support]=copy[state.phase]??['收到。',''];
    $('headline').textContent=title;$('support').textContent=support;$('support').hidden=!support;
    if(state.resultTitle)$('headline').textContent=state.resultTitle;
    $('recordClock').hidden=!take||take.status==='opening';
    if(pushToTalk){
      if(take){
        $('headline').textContent={opening:'正在打开麦克风。',recording:'录音中。',ready:'录音已停止。'}[take.status];
        $('support').hidden=true;
      }else if(['prepare','wake','listening','followup'].includes(state.phase)&&!state.resultTitle&&!state.error){
        if(['listening','followup'].includes(state.phase))$('headline').textContent='准备好了。';
        $('support').textContent=state.phase==='prepare'?'点「录音」时才会开启麦克风。':'点「录音」开始，点「发送」提交。';
        $('support').hidden=false;
      }
    }
    if(state.phase==='dictating'){
      $('headline').textContent='我在听。';$('support').hidden=false;
      $('support').textContent=state.error||'说出问题或安排，停顿 2.5 秒自动提交。';
    }
    if(state.phase==='wake'&&state.error){$('support').textContent=state.error;$('support').hidden=false;}
    if(state.phase==='wake'&&!prefs.microphone){$('support').textContent='轻触开始汇报。';$('support').hidden=false;}
    if(state.phase==='listening'&&!prefs.microphone){$('headline').textContent='想听哪一天？';$('support').hidden=true;}
    for(const id of ['dateLine','eventTime','nextEvent'])$(id).hidden=true;
    $('actions').replaceChildren();
    const showTranscript=state.transcript&&state.intent&&['understanding','reading','followup','error'].includes(state.phase);
    $('transcript').hidden=!showTranscript;$('transcript').textContent='「'+state.transcript+'」';
    $('progress').hidden=!processing();$('stage').textContent={transcribing:'本地语音识别',understanding:'语义处理',reading:'读取日程',connecting:'连接节点'}[state.phase]||'';
    if(state.phase==='transcribing')$('headline').textContent='听到了。';
    if(state.phase==='understanding')paintPending();
    $('level').hidden=!capture||(!gate.enabled&&take?.status!=='recording');
    $('endSession').hidden=!state.running;
    updateConnection();
    if(localOnly&&state.running&&!state.starting){
      $('micMode').hidden=true;
      if(state.phase==='wake')$('support').hidden=true;
    }else if(state.phase==='prepare'||state.phase==='suspended'){action('开始使用',start,true);action('节点设置',openSettings);}
    else if(state.phase==='connecting'){action('取消',()=>stop('prepare'));}
    else if(['standby','attention','uncertain'].includes(state.phase))action('仅触控使用',touchOnly);
    else if(state.phase==='wake'){
      if(pushToTalk)recordButton();else if(capture)action('说日程',dictate,true);
      action('开始汇报',activate,!prefs.microphone);
      if(missed)action('核对原话',()=>openText(missed));else action('键入',openText);
    }else if(state.phase==='recording'&&take){
      action('取消',cancelTake);
      if(take.status!=='opening')action('发送',sendTake,true);
    }else if(state.phase==='dictating'){
      action('我说完了',()=>{if(!gate.flush())setPhase('dictating','没有听到可用语音，请再说一次。');},true);
      action('取消',()=>setPhase(state.intent?'followup':'wake'));
    }
    else if(['listening','followup'].includes(state.phase)){
      if(pushToTalk)recordButton();
      dayChoices();if(capture&&state.phase==='listening')action('我说完了',()=>{if(!gate.flush())setPhase('listening','没有听到可用语音。');});
      if(state.error){$('support').textContent=state.error;$('support').hidden=false;}
    }else if(processing()){action(state.phase==='understanding'?'停止等待':'取消',()=>{
      const saved=pending?.confirmed;
      cancelOperation();if(state.intent)simulation?.interrupt('pause');
      setPhase(state.intent?'followup':'wake',saved?.detail||'',saved?.title||'');
    });}
    else if(state.phase==='briefing'){
      const agenda=state.agenda,items=agenda.items,item=items[state.index];
      $('dateLine').hidden=false;$('dateLine').textContent=dateLabel(agenda.date)+(items.length?'　'+(state.index+1)+' / '+items.length:'');
      if(!item){$('headline').textContent='这一天，留白。';$('support').textContent='目前没有安排。';$('support').hidden=false;}
      else{
        $('eventTime').hidden=false;$('eventTime').textContent=clockLabel(item.start_at||item.due_at);$('eventTime').dataset.untimed=String(!item.start_at&&!item.due_at);
        $('headline').textContent=item.title;$('support').hidden=false;
        $('support').textContent=item.status==='needs_clarification'?'时间待明确':item.kind==='task'?'截止任务':item.end_at?clockLabel(item.end_at)+' 结束':'';
        if(item.start_at){const startDay=new Intl.DateTimeFormat('sv-SE',{timeZone:agenda.timezone}).format(new Date(item.start_at));if(startDay!==agenda.date)$('support').textContent='始于 '+startDay+' · '+$('support').textContent;}
        const next=items[state.index+1];if(next){$('nextEvent').hidden=false;const time=document.createElement('time');time.textContent=clockLabel(next.start_at||next.due_at);const title=document.createElement('span');title.textContent=next.title;$('nextEvent').replaceChildren(time,title);}
        if(state.index>0)action('上一项',()=>navigate(-1));if(state.index<items.length-1)action('下一项',()=>navigate(1),true);
      }
      if(prefs.output==='device'&&items.length)action(state.speaking?'停止播报':'播报',()=>state.speaking?stopSpeaking():speak());
      if(prefs.output==='orin'&&state.speaking)action('停止播报',()=>{
        stopSpeaking();simulation?.interrupt('pause');state.agenda=null;setPhase('listening');
      });
      if(prefs.output==='orin'&&state.error){$('support').textContent=state.error;$('support').hidden=false;}
      if(pushToTalk)recordButton();else if(capture)action('说日程',dictate);
      action('再问一天',()=>{stopSpeaking();simulation?.interrupt('pause');state.agenda=null;setPhase('followup');},!items.length);action('结束',complete);
    }else if(state.phase==='complete')action('再聊一次',activate,true);
    else if(state.phase==='error'){
      if(state.running&&canInteract()){if(pushToTalk)recordButton();else action('重新说',()=>setPhase(state.intent?'listening':'wake'),true);if(state.intent)action('选择日期',openDate);}
      else action('重新开始',start,true);action('节点设置',openSettings);
    }
    const runtime={component:'Meridian Web Node',device_id:deviceId,phase:state.phase,presence:state.presence,connected:state.connected,
      awake:state.awake,folded_away:foldedAway,heartbeat:link,simulation_error:simulationError,
      detector:vision.engine,follow:cameraClient?.baseFollow?followDetails(cameraClient):lastFollow,
      ...(demoMode?{base_control:'manual_terminal',camera_only:localOnly}:{}),
      processors:{speech:prefs.speech,calendar:prefs.calendar,assistant:prefs.assistant},assistant_enabled:!!state.config?.assistant_enabled,
      camera:!!vision.stream,microphone:!!capture,secure_context:isSecureContext,request_id:state.lastRequest,error:state.phase==='error'?state.error:null,checked_at:new Date().toISOString()};
    $('diagnostics').textContent=JSON.stringify(runtime,null,2);
  }
  function cancelOperation(){state.operation++;operationAbort?.abort();operationAbort=null;state.busy=false;gate.set(false);}
  function begin(phase){cancelOperation();state.busy=true;operationAbort=new AbortController();const operation=state.operation;setPhase(phase);return {operation,signal:operationAbort.signal};}
  function current(job){return job.operation===state.operation&&!job.signal.aborted&&state.running;}
  function finish(job){if(current(job)){state.busy=false;updateGate();}}
  function stopSpeaking(){clearTimeout(turnTimer);turnTimer=null;cardPending=false;cardVersion++;state.speaking=false;externalAudio?.abort();externalAudio=null;window.speechSynthesis?.cancel();updateGate();if(state.phase==='briefing')paint();}
  function stop(phase='prepare'){
    const notify=state.running&&state.connected;
    heartbeatAbort?.abort();heartbeatAbort=null;clearTimeout(reconnectTimer);link.failures=0;
    lastFace=0;foldedAway=false;baseState='off';localOnly=false;
    state.run++;state.running=false;state.starting=false;state.awake=false;state.intent=false;cancelOperation();stopSpeaking();
    finder?.close();closeSimulation();clearPrivate();
    closeMic();vision.stop();state.presence='absent';state.target=null;
    if(demoMode)showDemoIntent(null);
    wakeLock?.release().catch(()=>{});wakeLock=null;setPhase(phase);
    if(notify)heartbeat(true).catch(()=>{});
  }
  function fail(error){
    if(error?.name==='AbortError')return;
    const message=error?.name==='NotAllowedError'?'相机或麦克风尚未授权。请在浏览器里允许，或在节点设置中选择只用触控。':error?.message||'节点暂时不可用。';
    if(state.starting)stop('prepare');else{cancelOperation();stopSpeaking();if(state.intent)simulation?.interrupt('pause');}
    setPhase('error',message);
  }
  async function connect(){
    offlineStart=false;
    try{state.config=await api.call('web-node/config');state.connected=true;link.failures=0;fillNodes();$('connectionStatus').textContent='已连接 '+state.config.name;$('assistantStatus').textContent=state.config.assistant_enabled?'OpenClaw 请求入口已启用':'OpenClaw 暂未启用 · 可转写与按日期查看';return true;}
    catch(error){state.connected=false;offlineStart=demoMode&&!!error.transient;$('connectionStatus').textContent=error.status===401?'请输入节点访问口令':error.message;return false;}
    finally{
      $('processorSettings').hidden=$('outputSettings').hidden=!state.connected;
      $('simulationOption').disabled=!state.config?.capabilities?.companion_simulation;
      $('speakerOption').hidden=$('speakerOption').disabled=!state.config?.capabilities?.jetson_speaker;
      updateFollowOption();
      $('voiceOutput').disabled=!state.connected;
      if(state.connected){
        prefs.output??=state.config.default_output||'screen';
        if(prefs.output==='orin'&&$('speakerOption').disabled)prefs.output='screen';
        $('voiceOutput').value=prefs.output;
      }
      paint();
    }
  }
  function closeMic(){
    captureAbort?.abort();captureAbort=null;
    capture?.close();capture=null;gate.set(false);
    $('level').style.setProperty('--level',0);
  }
  function openMic(clip=null){
    const controller=new AbortController();captureAbort=controller;
    return window.AmbientBrowserAudio.openCapture((samples,time,rate)=>{
      if(controller.signal.aborted||!state.running)return;
      if(clip){
        if(take!==clip||clip.status!=='recording')return;
        clip.gate.push(samples,time,rate);
        clip.elapsed+=samples.length/rate;
        if(clip.elapsed>=30){stopTake();return;}
        showClock(clip);
      }else gate.push(samples,time,rate);
      if(performance.now()-lastLevel>100){lastLevel=performance.now();const rms=Math.sqrt(samples.reduce((sum,x)=>sum+x*x,0)/samples.length);$('level').style.setProperty('--level',Math.min(1,rms*14));}
    },error=>{if(!controller.signal.aborted){stop('suspended');setPhase('error',error.message);}},controller.signal,prefs.micId||'',window.MeridianWebCore.openInput).catch(error=>{
      // A browser can also abort if it cannot load the audio worklet.
      if(error.name==='AbortError'&&!controller.signal.aborted)throw new Error('录音模块未能启动，请检查连接后重试。');
      throw error;
    });
  }
  async function chooseMic(value){
    if(value===manual||switching||take||processing()||!prefs.microphone||state.phase==='dictating')return;
    const run=state.run;
    if(state.running&&!value){
      switching=true;paint();
      try{
        const opened=await openMic();
        if(!opened||run!==state.run){opened?.close();return;}
        capture=opened;
      }catch(error){if(run===state.run)fail(error);return;}
      finally{switching=false;paint();}
    }else if(value)closeMic();
    manual=value;save(localStorage,'meridian.web.manual',value);
    updateGate();paint();
  }
  $('autoMic').addEventListener('click',()=>chooseMic(false));
  $('manualMic').addEventListener('click',()=>chooseMic(true));
  function showClock(clip){
    const seconds=Math.min(30,Math.floor(clip.elapsed));
    if(clip.seconds===seconds)return;
    clip.seconds=seconds;
    $('recordClock').textContent='0:'+String(seconds).padStart(2,'0')+' / 0:30';
  }
  async function startTake(){
    if(take||switching||!manual||!prefs.microphone||!canInteract()||state.busy)return;
    if(state.phase==='briefing'){stopSpeaking();simulation?.interrupt('pause');}
    const clip={status:'opening',elapsed:0,previous:state.phase,message:state.error,title:state.resultTitle,review:reviewQuestion};
    clip.gate=new SpeechGate(segment=>{clip.segment=segment;});
    take=clip;setPhase('recording');
    try{
      const opened=await openMic(clip);
      if(take!==clip){opened?.close();return;}
      if(!opened){cancelTake();return;}
      capture=opened;clip.status='recording';clip.gate.set(true,'manual');
      $('recordClock').dataset.live='true';showClock(clip);paint();
      clip.timer=setTimeout(()=>{if(take===clip)stopTake();},30000);
    }catch(error){if(take===clip){discardTake();fail(error);}}
  }
  function discardTake(){
    if(!take)return;
    clearTimeout(take.timer);take.gate.reset();take=null;closeMic();
  }
  function cancelTake(){
    if(!take)return;
    const {previous,message,title,review}=take;
    discardTake();setPhase(previous,message,title,review);
  }
  function stopTake(){
    if(take?.status!=='recording')return;
    clearTimeout(take.timer);closeMic();
    take.gate.flush();take.status='ready';
    $('recordClock').dataset.live='false';showClock(take);paint();
  }
  async function sendTake(){
    if(!take||take.status==='opening')return;
    stopTake();
    const segment=take.segment;
    discardTake();
    if(!segment){setPhase('error','没有听到可用语音，请重新录音。');return;}
    await handleSegment(segment);
  }
  async function start(){
    if(state.running||document.hidden)return;
    // Snapshot this phone's preference only on an explicit new start.
    const follow=!demoMode&&prefs.baseFollow===true&&prefs.camera&&state.config?.capabilities?.base_follow===true;
    stop('prepare');
    if(!state.config||!state.connected){
      if(await connect()){setPhase('prepare');$('support').textContent='节点已连接，轻触开始使用。';$('support').hidden=false;return;}
      if(!offlineStart||!prefs.camera){openSettings();return;}
      localOnly=true;
    }
    if((prefs.camera||prefs.microphone)&&!isSecureContext)throw new Error('相机与麦克风需要 HTTPS，请在 iPad Safari 打开节点的安全地址。');
    simulationError=null;lastFollow=null;state.running=true;state.starting=true;const run=state.run;setPhase('connecting');
    // AudioContext.resume begins in the user gesture before any await.
    const microphone=!localOnly&&prefs.microphone&&!manual?openMic():Promise.resolve(null);
    const camera=prefs.camera?vision.start(prefs.cameraId||'',follow):Promise.resolve();
    const paired=!localOnly&&['simulation','orin'].includes(prefs.output);
    const supported=prefs.output==='orin'?state.config?.capabilities?.jetson_speaker:state.config?.capabilities?.companion_simulation;
    const opening=((paired&&supported)||follow)?startSimulation(prefs.camera,follow):null;
    const results=await Promise.allSettled([microphone,camera]);
    if(run!==state.run){if(results[0].status==='fulfilled')results[0].value?.close();return;}
    capture=results[0].status==='fulfilled'?results[0].value:null;
    const rejected=results.find(result=>result.status==='rejected');if(rejected){fail(rejected.reason);return;}
    if(paired&&!supported){fail(new Error('当前节点不支持所选输出。'));return;}
    if(opening){
      await opening;
      if(run!==state.run||!state.running)return;
    }
    state.starting=false;
    if(!demoMode)finder?.open();
    if(!prefs.camera){state.presence='disabled';state.awake=true;}
    if(cameraClient)cameraClient.acquired=prefs.camera&&state.awake;
    if(demoMode&&state.presence==='present'&&performance.now()-lastFrame<1000)showDemoIntent(state.target);
    // After opening or permission prompts, follow only the next live sample.
    if(!demoMode&&!follow&&state.presence==='present'&&performance.now()-lastFrame<1000)simulation?.seen(state.target);
    setPhase(state.presence==='multiple'?'uncertain':state.awake?'wake':'standby');
    if(navigator.wakeLock?.request)navigator.wakeLock.request('screen').then(lock=>{if(run===state.run&&state.running)wakeLock=lock;else lock.release();}).catch(()=>{});
    heartbeat().catch(()=>{});
  }
  function confirmIntent(){
    forgetMiss();
    if(!state.intent)simulation?.activate();
    state.intent=true;state.agenda=null;
  }
  function activate(){if(!canInteract())return;confirmIntent();state.transcript='';setPhase('listening');}
  function dictate(){
    if(!canInteract()||!capture)return;
    if(state.phase==='briefing'){
      stopSpeaking();simulation?.interrupt('pause');state.agenda=null;
    }
    forgetMiss();state.transcript='';setPhase('dictating');
  }
  async function touchOnly(){
    foldedAway=false;
    finder?.close();vision.stop();closeMic();prefs.camera=false;prefs.microphone=false;state.presence='disabled';state.target=null;state.awake=true;
    baseState='off';
    if(simulation){const run=state.run;closeSimulation();setPhase('connecting');await startSimulation(false);if(run!==state.run)return;}
    else closeSimulation();
    activate();
  }
  function complete(){
    cancelOperation();stopSpeaking();simulation?.interrupt('finish');clearPrivate();setPhase('complete');
    wakeTimer=setTimeout(()=>{if(canInteract()&&state.phase==='complete')setPhase('wake');},2200);
  }
  async function transcribe(segment,job){
    const samples=await window.AmbientBrowserAudio.resample(segment.samples,segment.sampleRate);if(!current(job))return null;
    const wav=window.AmbientBrowserAudio.encodeWav(samples),id=uuid();state.lastRequest=id;
    const query=new URLSearchParams({request_id:id,recorded_at:segment.recordedAt,device_id:deviceId,processor:prefs.speech});
    try{
      let result;
      for(let attempt=0;attempt<2;attempt++){
        try{result=await api.call('web-node/transcriptions?'+query,{method:'POST',body:wav,headers:{'Content-Type':'audio/wav'},signal:job.signal,timeout:20000});break;}
        catch(error){if(job.signal.aborted||attempt||error.status&&error.status<500)throw error;}
      }
      const deadline=Date.now()+125000;
      let firstPoll=true;
      while(current(job)&&['queued','transcribing'].includes(result.status)){
        $('stage').textContent=result.status==='queued'?'等待语音识别':'本地语音识别';
        await pause(firstPoll?320:650,job.signal);firstPoll=false;
        if(Date.now()>deadline)throw new Error('语音转写超时，请重新录制。');
        result=await api.call('web-node/transcriptions/'+id,{signal:job.signal});
      }
      if(!current(job))return null;if(result.status!=='done')throw new Error(result.error||'语音转写未完成。');return result.text;
    }finally{
      if(job.signal.aborted)api.call('web-node/transcriptions/'+id,{method:'DELETE',timeout:4000}).catch(()=>{});
    }
  }
  function pause(ms,signal){return new Promise((resolve,reject)=>{const cancel=()=>{clearTimeout(timer);reject(new DOMException('已取消','AbortError'));};const timer=setTimeout(()=>{signal.removeEventListener('abort',cancel);resolve();},ms);signal.addEventListener('abort',cancel,{once:true});if(signal.aborted)cancel();});}
  async function handleSegment(segment){
    if(state.busy||!canInteract())return;
    const direct=state.phase==='dictating';
    if(state.phase==='briefing'){
      stopSpeaking();simulation?.interrupt('pause');state.agenda=null;
    }
    forgetMiss();
    const job=begin('transcribing');
    character.acknowledge?.();
    try{
      const text=await transcribe(segment,job);if(!current(job))return;
      if(!text?.trim()){setPhase(direct?'dictating':segment.purpose==='wake'?'wake':'listening','没有识别到可用语音，请再说一次。');return;}
      const result=wake(text,prefs.phrase);
      if(segment.purpose==='wake'&&!result.matched){offerReview(text,segment.recordedAt);return;}
      confirmIntent();state.transcript=text;state.anchor=segment.recordedAt;
      const command=result.matched?result.rest:text;
      if(/^(?:结束(?:对话|会话|汇报)?|再见|停止汇报)$/u.test(normalize(command))){complete();return;}
      if(command)await query(command,segment.recordedAt,job);
      else setPhase('listening');
    }catch(error){if(current(job))fail(error);}finally{finish(job);}
  }
  function paintPending(){
    const info=pending;
    if(!info||state.phase!=='understanding'||!current(info.job))return;
    const ms=performance.now()-stageStarted;
    let title='收到。',detail='',stage={interpreting:'正在理解',sending:'正在提交',queued:'已接收，正在排队',processing:'正在理解',dispatched:'已交给日程助手',checking:'正在核对回执'}[info.status]||'正在处理';
    if(info.confirmed){
      title=info.confirmed.title;detail=info.confirmed.detail;stage='已收到操作回执，等待处理结束';
    }else if(ms>=1300){
      title=info.date?.label||'正在理解。';
      if(info.date)detail=info.date.word+(info.count==null?'':' · 日历中有 '+info.count+' 项安排');
      if(ms>=10000&&info.status==='processing')stage='仍在处理，无需重复提交';
    }
    for(const [id,value] of [['headline',title],['support',detail],['stage',stage]]){
      if($(id).textContent!==value)$(id).textContent=value;
    }
    $('support').hidden=!detail;
    // Useful context for slow turns only. The write never waits on this read.
    if(ms>=3000&&info.date&&!info.checked&&!info.confirmed){
      info.checked=true;
      const params=new URLSearchParams({day:info.date.day,recorded_at:info.anchor,processor:prefs.calendar});
      api.call('web-node/agenda?'+params,{signal:info.job.signal,timeout:4500}).then(value=>{
        if(info!==pending||!current(info.job)||info.confirmed||value.date!==info.date.day)return;
        info.count=value.items.length;paintPending();
      }).catch(()=>{});
    }
  }
  async function query(text,anchor,job){
    if(!state.intent||!current(job))return;
    const day=shortcut(text);if(day){await agenda(day,anchor,job);return;}
    if(!state.config.assistant_enabled){setPhase('followup','已保留识别文字。OpenClaw 暂未启用，请直接选择日期。');return;}
    const interpret=state.config.capabilities?.agenda_intent&&prefs.assistant===(state.config.defaults?.assistant||'local')&&
      text.length<=320&&!preferCalendarTools(text);
    const info={job,anchor,date:previewDay(text,anchor,state.config.timezone),status:interpret?'interpreting':'sending'};
    pending=info;setPhase('understanding');
    if(interpret){
      // This is a read-only classification. A timeout, an unrecognized day
      // or a lost reply must never re-submit a question to the write queue.
      const decision=await api.json('web-node/agenda-intent',{text,recorded_at:anchor,processor:prefs.assistant},
        {signal:job.signal,timeout:11000}).catch(()=>null);
      if(!current(job))return;
      if(decision?.kind==='agenda'&&/^\d{4}-\d{2}-\d{2}$/.test(decision.day)&&(!info.date||info.date.day===decision.day)){
        await agenda(decision.day,anchor,job);return;
      }
      if(decision?.kind!=='continue'){
        const unavailable=!decision||decision.kind==='unavailable';
        setPhase('followup',unavailable?'暂时没连上语义节点。可以直接选择日期。':'请指定一天，我来汇报当天的安排。','',{text,anchor});
        return;
      }
      info.status='sending';paintPending();
    }
    const requestId=uuid();state.lastRequest=requestId;
    let result;
    try{
      result=await api.json('web-node/requests',{text,recorded_at:anchor,request_id:requestId,processor:prefs.assistant},{signal:job.signal});
    }catch(error){
      if(!current(job)||!error.transient)throw error;
      info.status='checking';paintPending();
      // The POST may have committed upstream. Only look up its existing receipt.
      try{result=await api.call('web-node/receipts/'+requestId,{signal:job.signal});}
      catch{throw new Error('尚未确认提交结果，请先在 Mac「对话动态」核对，避免重复添加。');}
    }
    if(!current(job))return;
    state.lastRequest=result.id;
    const deadline=Date.now()+150000;let polls=0,failures=0;
    while(current(job)&&['queued','processing','dispatched'].includes(result.status)){
      info.status=result.status;
      if(committed(result).length)info.confirmed=receipt(result);
      paintPending();
      if(Date.now()>deadline){
        if(info.confirmed){setPhase('followup','后续结果未确认，请核对日程。',info.confirmed.title);return;}
        throw new Error('理解尚未完成。已保留文字，请先核对处理记录，避免重复提交。');
      }
      await pause([300,500,750][polls++]||1000,job.signal);
      if(!current(job))return;
      try{
        result=await api.call('web-node/requests/'+result.id+'?'+new URLSearchParams({processor:prefs.assistant}),{signal:job.signal});
        failures=0;
      }catch(error){
        if(!current(job))return;
        if(error.transient&&++failures<=2)continue;
        if(info.confirmed&&error.transient){setPhase('followup','后续结果未确认，请核对日程。',info.confirmed.title);return;}
        throw error;
      }
    }
    if(!current(job))return;
    const outcome=receipt(result);
    setPhase('followup',outcome.detail,outcome.title);
  }
  async function agenda(day,anchor,job){
    if(!state.intent||!current(job))return;stopSpeaking();setPhase('reading');
    const client=simulation;
    let report=null;
    if(client){
      try{report=await client.report(day,anchor,prefs.calendar,job.signal);}
      catch(error){
        if(!current(job))return;
        if(error.status===401||error.status===403)throw error;
        // Only a read may fall back to the screen. Never resubmit a command.
        loseSimulation(client,error);
      }
    }
    const result=report?report.agenda:await api.call('web-node/agenda?'+new URLSearchParams({day,recorded_at:anchor,processor:prefs.calendar}),{signal:job.signal});
    if(!current(job))return;state.agenda=result;state.index=0;setPhase('briefing');
    if(report)advanceAfter(report);
  }
  async function readDay(day){if(!canInteract())return;state.intent=true;const job=begin('reading');try{await agenda(day,new Date().toISOString(),job);}catch(error){if(current(job))fail(error);}finally{finish(job);}}
  async function externalCard(result,version){
    const client=simulation, controller=new AbortController();
    if(!client||!canInteract()||!state.agenda)return;
    externalAudio=controller;state.speaking=true;state.error='';updateGate();paint();
    let status;
    try{
      const ack=await client.send('play',{index:state.index,card_seq:result.card_seq},controller.signal);
      status=ack.playback;
    }catch{status='unavailable';}
    if(version!==cardVersion||controller.signal.aborted||client!==simulation||state.phase!=='briefing')return;
    externalAudio=null;
    if(status!=='done'){
      state.speaking=false;
      state.error=status==='busy'?'扬声器正在使用，仍可翻页。':'外放暂不可用，仍可翻页。';
      updateGate();paint();return;
    }
    // Keep capture gated across the end of the sound and the next card load.
    scheduleNext(version,420);
  }
  function advanceAfter(result){
    if(result.mode==='orin'){externalCard(result,cardVersion);return;}
    const speech=result.commands.find(c=>c.device==='speaker'&&c.action==='say');
    if(!speech)return;
    scheduleNext(cardVersion,speech.duration_ms);
  }
  function scheduleNext(version,delay){
    turnTimer=setTimeout(()=>{
      if(version!==cardVersion||!state.agenda||!canInteract()||state.phase!=='briefing')return;
      turnTimer=null;
      if(state.index+1<state.agenda.items.length){navigate(1);return;}
      state.speaking=false;
      if(!capture||foldedAway&&!gate.count){complete();return;}
      // Retain the confirmed conversation. A new utterance may be either a
      // question or a change. Don't clear a clip that has already started.
      simulation?.interrupt('pause');state.agenda=null;state.transcript='';setPhase('listening');
    },delay);
  }
  async function navigate(offset){
    if(!state.agenda||!canInteract())return;
    stopSpeaking();const version=cardVersion;
    const index=Math.max(0,Math.min(state.agenda.items.length-1,state.index+offset));
    if(simulation){
      cardPending=true;
      if(simulation.output==='orin'){state.speaking=true;updateGate();}
      try{
        const result=await simulation.send('card',{index});
        if(version!==cardVersion||!state.agenda)return;
        state.index=index;state.error='';
        advanceAfter(result);
      }catch(error){if(version===cardVersion)fail(error);return;}
      finally{if(version===cardVersion)cardPending=false;}
    }
    state.index=index;stageStarted=performance.now();paint();
  }
  function speak(){
    const synth=window.speechSynthesis,voices=synth?.getVoices().filter(voice=>/^zh\b/i.test(voice.lang)&&voice.localService);
    if(!voices?.length){$('support').textContent='没有可用的本机中文语音，可以继续查看文字。';$('support').hidden=false;return;}
    stopSpeaking();state.speaking=true;updateGate();paint();const operation=state.operation;
    const next=()=>{
      if(!state.speaking||operation!==state.operation||!state.agenda)return;
      const item=state.agenda.items[state.index],utterance=new SpeechSynthesisUtterance(clockLabel(item.start_at||item.due_at)+'，'+item.title+(item.kind==='task'?'，截止任务':''));
      utterance.voice=voices[0];utterance.lang=voices[0].lang;
      utterance.onend=()=>{if(!state.speaking||operation!==state.operation)return;if(state.index<state.agenda.items.length-1){state.index++;paint();next();}else{state.speaking=false;updateGate();paint();}};
      utterance.onerror=()=>{state.speaking=false;updateGate();paint();$('support').textContent='声音暂不可用，日程仍可阅读。';$('support').hidden=false;};synth.speak(utterance);
    };next();
  }
  function updateFollowOption(){
    const available=!demoMode&&state.connected&&state.config?.capabilities?.base_follow===true&&$('useCamera').checked;
    $('baseFollowOption').hidden=$('baseFollow').disabled=!available;
    // Hiding the control while the camera is off preserves the user's choice.
  }
  const sources=[['cameraInput','cameraId','videoinput','useCamera'],['micInput','micId','audioinput','useMicrophone']];
  const {MAC_CAMERA}=window.MeridianWebCore;
  let listGeneration=0,cameraCheck=null;
  function showInputs(){
    $('checkCamera').hidden=!window.MeridianWebCore.desktopMac(navigator);
    for(const [id,key,,toggle] of sources){
      $(id+'Row').hidden=!$(toggle).checked||(!window.MeridianWebCore.desktopMac(navigator)&&!prefs[key]&&$(id).options.length<3);
    }
  }
  async function fillInputs(refresh=false){
    const generation=++listGeneration;
    const choices=sources.map(([id,key])=>refresh&&$(id).options.length?$(id).value:prefs[key]||'');
    for(const [id] of sources)$(id).disabled=true;
    let devices=[];
    try{devices=await navigator.mediaDevices.enumerateDevices();}catch{}
    if(generation!==listGeneration||!$('settings').open)return;
    const mac=window.MeridianWebCore.desktopMac(navigator);
    sources.forEach(([id,,kind],i)=>{
      const select=$(id),chosen=choices[i];
      const available=devices.filter(d=>d.kind===kind&&d.label&&d.deviceId&&!['default','communications'].includes(d.deviceId));
      const builtin=mac&&window.MeridianWebCore.builtInInput(available,kind);
      const option=(value,text)=>{
        const item=document.createElement('option');item.value=value;item.textContent=text;select.append(item);
      };
      select.replaceChildren();
      option('',mac?'自动 · 优先 Mac 内建':'自动');
      if(chosen===MAC_CAMERA&&kind==='videoinput')option(chosen,'Mac 内建摄像头');
      else if(chosen&&!available.some(d=>d.deviceId===chosen))option(chosen,'上次选择的设备（暂不可见）');
      for(const d of available)option(d.deviceId,d.label);
      select.value=chosen;select.disabled=false;
      if(builtin)select.options[0].textContent='自动 · '+available.find(d=>d.deviceId===builtin).label;
    });
    showInputs();
  }
  function cancelCameraCheck(){
    cameraCheck?.abort();cameraCheck=null;
    $('checkCamera').disabled=false;$('cameraResult').hidden=true;
  }
  $('settings').addEventListener('close',cancelCameraCheck);
  $('cameraInput').addEventListener('change',cancelCameraCheck);
  $('checkCamera').addEventListener('click',async()=>{
    if(cameraCheck||!$('settings').open||!$('useCamera').checked)return;
    const test=cameraCheck=new AbortController(),result=$('cameraResult'),field=$('cameraInput');
    $('checkCamera').disabled=true;result.hidden=false;result.textContent='正在试开内建摄像头…';
    let stream;
    try{
      stream=await window.MeridianWebCore.openCamera(MAC_CAMERA,test.signal);
      if(test.signal.aborted)return;
      const name=stream.getTracks()[0].label||'Mac 内建摄像头';
      // Save the type, not a permission-scoped hardware ID. This probe never
      // starts a session, attaches a detector or sends any network request.
      if(![...field.options].some(o=>o.value===MAC_CAMERA)){
        const item=document.createElement('option');item.value=MAC_CAMERA;item.textContent='Mac 内建摄像头';field.append(item);
      }
      field.value=MAC_CAMERA;
      result.textContent='已试开并选中 '+name+'。请保存。';
      fillInputs(true);
    }catch(error){
      if(!test.signal.aborted)result.textContent=error.message;
    }finally{
      stream?.getTracks().forEach(track=>track.stop());
      if(cameraCheck===test){cameraCheck=null;$('checkCamera').disabled=false;}
    }
  });
  $('useCamera').addEventListener('change',()=>{cancelCameraCheck();updateFollowOption();showInputs();});
  $('useMicrophone').addEventListener('change',showInputs);
  navigator.mediaDevices?.addEventListener?.('devicechange',()=>{if($('settings').open)fillInputs(true);});
  function openSettings(){
    if(state.running)stop('suspended');
    cancelCameraCheck();
    $('deviceName').value=prefs.name;$('token').value=api.token;$('wakePhrase').value=prefs.phrase;$('useCamera').checked=prefs.camera;$('useMicrophone').checked=prefs.microphone;$('voiceOutput').value=prefs.output||'';$('voiceOutput').disabled=!state.connected;fillNodes();$('settings').showModal();
    $('baseFollow').checked=prefs.baseFollow===true;updateFollowOption();
    fillInputs();
    $('simulationLog').hidden=true;
    if(prefs.output==='simulation'&&state.connected)closing.then(()=>api.call('web-node/companion/'+deviceId)).then(log=>{
      $('simulationDetails').textContent=JSON.stringify({source:log.source,plan:log.plan,history:log.history},null,2);
      $('simulationLog').hidden=false;
    }).catch(()=>{});
  }
  const nodeFields=[['speech','speechNode'],['calendar','calendarNode'],['assistant','assistantNode']];
  function fillNodes(){
    for(const [role,id] of nodeFields){
      const select=$(id);select.disabled=!state.connected;
      if(!state.config)continue;
      select.replaceChildren();
      for(const node of state.config.processors.filter(node=>node.roles.includes(role))){
        const option=document.createElement('option');option.value=node.id;option.textContent=node.name;select.append(option);
      }
      if(![...select.options].some(option=>option.value===prefs[role]))prefs[role]=state.config.defaults?.[role]||'local';
      select.value=prefs[role];
    }
  }
  function openText(draft=null){
    if(!canInteract())return;
    cancelOperation();editAnchor=draft?.anchor||null;
    $('textHeading').textContent=draft?'核对原话':'输入指令';
    $('queryText').value=draft?.text||'';
    $('textDialog').showModal();gate.set(false);
  }
  function openDate(){if(!canInteract())return;state.intent=true;cancelOperation();$('selectedDate').value=new Intl.DateTimeFormat('sv-SE',{timeZone:state.config.timezone}).format(new Date());$('dateDialog').showModal();gate.set(false);}
  function updateConnection(){
    const mac=window.MeridianWebCore.desktopMac(navigator);
    const cameraLabel=mac&&vision.stream?.getVideoTracks?.()[0]?.label;
    const status=[vision.stream?(cameraLabel||'相机已开启'):'相机未开启',capture?((mac&&capture.label)||'麦克风已开启'):'麦克风未开启'];
    if(demoMode&&vision.stream)status.push('跟随意图 '+demoIntent);
    if(baseState==='waiting')status.push('等待 Mac 连接 DeepSeek');
    if(baseState==='unavailable')status.push('DeepSeek 未返回有效策略');
    if(baseState==='disconnected')status.push('跟随连接已断开');
    if(baseState==='busy')status.push('等待另一台相机结束跟随');
    if(baseState==='planning')status.push(link.failures?'网络不稳 · 等待节点回执':'正在获取 DeepSeek 策略');
    if(baseState==='ready'&&cameraClient?.baseFollow)status.push(cameraClient.followLabel());
    if(baseState==='off'&&cameraClient?.baseFollow)status.push('跟随已结束');
    const label=state.running?status.join(' · '):'';
    if($('captureStatus').textContent!==label)$('captureStatus').textContent=label;
    const warning=link.failures?'心跳异常，正在重试':simulationError?(prefs.output==='orin'?'外放不可用，已保留屏幕显示':'模拟输出不可用，已保留屏幕显示'):'';
    $('connectionDot').dataset.connected=state.connected&&warning?'retry':String(state.connected);
    $('openSettings').title=warning||'节点';
    if(state.connected)$('connectionStatus').textContent=warning||'已连接 '+state.config.name+(demoMode?' · 手动演示':'');
    if(localOnly)$('connectionStatus').textContent='手动演示 · 仅相机，联网后请重新开始';
  }
  function probeConnection(){
    // Check reachability only. Never restart capture or repeat an instruction.
    const run=state.run;
    reconnectTimer=setTimeout(async()=>{
      if(run!==state.run||state.running||state.connected||document.hidden||$('settings').open)return;
      try{
        const config=await api.call('web-node/config',{timeout:5000});
        if(run!==state.run||state.running||$('settings').open)return;
        state.config=config;state.connected=true;link.recoveries++;setPhase('prepare');
      }catch(error){
        if(run===state.run&&error.transient)probeConnection();
      }
    },4000);
  }
  async function heartbeat(final=false){
    if(!state.connected||heartbeatAbort||(!final&&(!state.running||state.starting)))return;
    const abort=new AbortController(),started=performance.now();
    heartbeatAbort=abort;
    try{
      const client=!final&&cameraClient?.baseFollow?cameraClient:null;
      const result=await api.json('web-node/heartbeat',{device_id:deviceId,name:prefs.name.trim().slice(0,64)||'手机',
        phase:state.phase,presence:state.presence,camera:!!vision.stream,microphone:!!capture,
        ...(client&&state.config?.capabilities?.follow_health?{follow_health:client.health()}:{}),
        ...(client?.heartbeatStatus?{follow_run:client.identity.run_id}:{}),
        target:!demoMode&&state.presence==='present'?state.target:null},{timeout:4500,signal:abort.signal});
      if(abort.signal.aborted||final)return;
      if(client&&client===cameraClient){
        client.calibrate(result.server_ms,started);
        client.receipt(result);
      }
      if(link.failures)link.recoveries++;
      link.failures=0;updateConnection();
    }catch(error){
      if(abort.signal.aborted||final||!state.running)return;
      if(!link.failures)firstMiss=started;
      link.failures++;
      link.last_failure={at:new Date().toISOString(),reason:error.status||error.code||'network'};
      updateConnection();
      const denied=error.status===401||error.status===403;
      // A working response from another endpoint also proves the node is up.
      // Never count a heartbeat validation error or frame reorder as a disconnect.
      if(!denied&&(!error.transient||performance.now()-Math.max(firstMiss,api.lastSuccess)<16000))return;
      if(!denied&&demoMode&&vision.stream){
        // Preserve local presence and folding only. Drop private content and
        // microphone capture; reconnection must not replay or auto-record.
        localOnly=true;state.connected=false;state.run++;
        cancelOperation();stopSpeaking();closeMic();closeSimulation();clearPrivate();
        setPhase(state.presence==='multiple'?'uncertain':state.awake?'wake':'standby');
        return;
      }
      state.connected=false;stop('suspended');
      const message=denied?(error.status===401?'访问口令失效，请重新填写。':'节点拒绝访问，请检查网页地址。'):
        '节点持续未响应，采集已停止。正在检查连接。';
      $('connectionStatus').textContent=message;setPhase('error',message);
      if(!denied)probeConnection();
    }finally{if(heartbeatAbort===abort)heartbeatAbort=null;}
  }
  $('openSettings').addEventListener('click',openSettings);$('closeSettings').addEventListener('click',()=>$('settings').close());$('endSession').addEventListener('click',()=>stop('prepare'));
  $('settingsForm').addEventListener('submit',async event=>{
    event.preventDefault();
    if(cameraCheck)return;
    Object.assign(prefs,{name:$('deviceName').value.trim(),phrase:wakePhrase($('wakePhrase').value),camera:$('useCamera').checked,microphone:$('useMicrophone').checked});
    for(const [id,key] of sources)if(!$(id).disabled||$(id).value===MAC_CAMERA)prefs[key]=$(id).value;
    // Until the first authenticated response, these controls contain only HTML placeholders.
    if(state.connected){
      for(const [role,id] of nodeFields)prefs[role]=$(id).value;
      prefs.output=$('voiceOutput').value;
      if(!demoMode&&state.config?.capabilities?.base_follow===true)prefs.baseFollow=$('baseFollow').checked;
    }
    api.token=$('token').value.trim();
    if(await connect()){
      save(localStorage,'meridian.web.preferences',prefs);save(sessionStorage,'meridian.web.token',api.token);
      $('settings').close();setPhase('prepare');
    }
  });
  $('copyDiagnostics').addEventListener('click',async()=>{try{await navigator.clipboard.writeText($('diagnostics').textContent);$('copyDiagnostics').textContent='已复制';}catch{$('copyDiagnostics').textContent='可选中上方文字复制';}});
  $('closeText').addEventListener('click',()=>$('textDialog').close());$('closeDate').addEventListener('click',()=>$('dateDialog').close());
  for(const id of ['textDialog','dateDialog'])$(id).addEventListener('close',updateGate);
  $('textDialog').addEventListener('close',()=>{
    editAnchor=null;$('queryText').value='';
    if(state.phase==='wake'&&!missed)setPhase('wake');
  });
  $('textForm').addEventListener('submit',async event=>{
    event.preventDefault();const text=$('queryText').value.trim(),anchor=editAnchor||new Date().toISOString();
    $('textDialog').close();if(!text||!canInteract())return;
    confirmIntent();state.transcript=text;const job=begin('understanding');
    try{await query(text,anchor,job);}catch(error){if(current(job))fail(error);}finally{finish(job);}
  });
  $('dateForm').addEventListener('submit',event=>{event.preventDefault();const day=$('selectedDate').value;$('dateDialog').close();readDay(day).catch(fail);});
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden&&cameraCheck)cancelCameraCheck();
    if(!document.hidden)return;
    if(state.running)stop('suspended');
  });
  window.addEventListener('pagehide',()=>stop('suspended'));
  window.addEventListener('offline',()=>finder?.close());
  window.addEventListener('online',()=>finder?.open());
  setInterval(()=>{
    if(cameraClient?.baseFollow&&performance.now()-lastFrame>=500)cameraClient.hold();
    if(cameraClient?.baseFollow&&baseState==='ready')updateConnection();
    if(state.running&&state.presence==='present'&&performance.now()-lastFrame>1000)onPresence({state:'lost',target:null});
    checkAbsence();
  },250);
  setInterval(()=>{
    if(!processing())return;
    const seconds=Math.floor((performance.now()-stageStarted)/1000);
    $('elapsed').textContent=seconds?seconds+' 秒':'';
    paintPending();
  },500);
  setInterval(()=>heartbeat().catch(()=>{}),1000);
  character.setFolded(true,true);paint();connect().catch(()=>{});
})();
