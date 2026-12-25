/* Pure browser-node rules; no devices or network are opened on import. */
(function(root,factory){const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;else root.MeridianWebCore=api;})(typeof globalThis!=='undefined'?globalThis:this,()=>{
  'use strict';
  const normalize=text=>text.normalize('NFKC').toLowerCase().replace(/[\p{P}\p{Z}\s]/gu,'');
  const DEFAULT_WAKE='你好 / 您好';
  function desktopMac(nav){
    return /mac/i.test(nav.userAgentData?.platform||nav.platform||nav.userAgent||'')&&!(nav.maxTouchPoints>1);
  }
  const remoteInput=/iphone|ipad|continuity|连续互通|接续互通|接續互通|桌面视图|desk view/i;
  const MAC_CAMERA='mac-internal-camera';
  const internalLabel=name=>!!name&&!remoteInput.test(name)&&
    /facetime|macbook|imac|built[- ]?in|internal (camera|microphone)|内建|內建|内置/i.test(name);
  function builtInInput(devices,kind){
    return devices.find(d=>d.kind===kind&&d.deviceId&&
      !['default','communications'].includes(d.deviceId)&&internalLabel(d.label))?.deviceId;
  }
  function openCamera(selected,signal){
    const mac=desktopMac(navigator);
    return openInput('videoinput',selected,{
      ...(!selected&&!mac?{facingMode:'user'}:{}),
      width:{ideal:640},height:{ideal:480},frameRate:mac?{ideal:10}:{ideal:10,max:15}
    },signal);
  }
  // Keep the device ID inside this browser. An explicit choice must never
  // degrade to the system default if a device is missing or disconnected.
  async function openInput(kind,selected,constraints,signal){
    const media=navigator.mediaDevices,video=kind==='videoinput';
    const label=video?'摄像头':'麦克风';
    const mac=desktopMac(navigator),internal=video&&mac&&selected===MAC_CAMERA;
    const missing=()=>new Error(video&&mac?'已保存的摄像头编号不可用。请在「节点」点「使用 Mac 内建摄像头」。':'已保存的'+label+'不可用，请重新选择。');
    const wrong=()=>new Error(video&&mac?'浏览器没有提供 Mac 内建摄像头。请将浏览器默认摄像头改为 FaceTime HD。':'浏览器返回了其他'+label+'，已停止采集。');
    const check=()=>{if(signal?.aborted)throw new DOMException('已取消','AbortError');};
    const devices=async()=>{try{return await media.enumerateDevices();}catch{return [];}};
    const open=async (id,local=false)=>{
      check();
      const rule=id?{...constraints,deviceId:{exact:id}}:constraints;
      let stream;
      try{
        stream=await media.getUserMedia(video?{audio:false,video:rule}:{audio:rule,video:false});
        check();
        const track=stream.getTracks()[0],actual=track?.getSettings?.()?.deviceId;
        if(!track||track.readyState==='ended')throw new Error(label+'在启动时断开了。');
        if(local&&remoteInput.test(track.label))throw wrong();
        if(id&&actual&&actual!==id&&!(local&&internalLabel(track.label)))throw wrong();
        return stream;
      }catch(error){
        stream?.getTracks().forEach(track=>track.stop());
        check();
        if(error.name==='NotAllowedError')throw new Error('浏览器未获准使用'+label+'。请允许此网站访问'+label+'。');
        if(error.name==='NotReadableError'||error.name==='AbortError')throw new Error(label+'启动失败，请先关闭其他使用它的程序或标签页。');
        if(error.name==='OverconstrainedError'&&error.constraint&&error.constraint!=='deviceId')
          throw new Error(label+'不支持采集参数 '+error.constraint+'。');
        if(['NotFoundError','OverconstrainedError'].includes(error.name)){
          if(local)throw error;
          if(id)throw missing();
          throw new Error('浏览器没有找到可用的'+label+'。');
        }
        throw error;
      }
    };
    if(!mac)return open(selected);
    const openLocal=async id=>{
      // A permission change can rotate the browser's opaque device IDs.
      for(let attempt=0;attempt<2;attempt++){
        try{return await open(id,true);}
        catch(error){
          if(!['NotFoundError','OverconstrainedError'].includes(error.name))throw error;
          const fresh=attempt===0&&builtInInput(await devices(),kind);
          if(!fresh||fresh===id)break;
          id=fresh;
        }
      }
      throw new Error(label+'已列出，但浏览器无法打开。请在浏览器设置中将内建设备设为默认。');
    };
    const before=await devices(),builtin=builtInInput(before,kind);
    if(selected&&!internal&&selected!==builtin)return open(selected);
    if(builtin)return openLocal(builtin);
    // Before first consent, the browser may hide every hardware label.
    // Never attach that permission stream to the detector or audio graph
    // until the actual source has been checked.
    if(before.some(d=>d.kind===kind&&remoteInput.test(d.label))&&!before.some(d=>d.kind===kind&&!d.label))throw wrong();
    const stream=await open('');
    try{
      const after=await devices();check();
      const actual=stream.getTracks()[0],id=builtInInput(after,kind);
      if(id&&!internalLabel(actual?.label)&&(id!==actual?.getSettings?.()?.deviceId||remoteInput.test(actual?.label))){
        stream.getTracks().forEach(track=>track.stop());
        return openLocal(id);
      }
      if(remoteInput.test(actual?.label)||(internal&&!id&&!internalLabel(actual?.label)))throw wrong();
      return stream;
    }catch(error){stream.getTracks().forEach(track=>track.stop());throw error;}
  }
  function wakePhrase(value){
    const phrase=value?.trim()||DEFAULT_WAKE;
    // Existing phones may still have the old built-in greeting saved.
    return /^(?:你好，Meridian|你好|您好|你好\s*[/／]\s*您好)$/u.test(phrase)?DEFAULT_WAKE:phrase;
  }
  function wake(text,phrase=DEFAULT_WAKE){
    const a=normalize(text),builtin=wakePhrase(phrase)===DEFAULT_WAKE;
    // Prefer the full legacy greeting so that the optional name never reaches
    // the calendar processor. Whisper can also spell it "Miridian".
    const prefix=builtin?a.match(/^[你您]好(?:m[ei]ridian)?/u)?.[0]:normalize(phrase);
    if(!prefix||!a.startsWith(prefix))return {matched:false,rest:''};
    // Normalization is only for matching. Keep times, names and sentence
    // boundaries in the actual request (14:30 must not become 1430).
    let end=0;
    for(const char of text){
      end+=char.length;
      if(normalize(text.slice(0,end)).length>=prefix.length)break;
    }
    const tail=text.slice(end);
    if(builtin&&prefix.length===2&&/^(?:像|好|久|奇|不容易)/u.test(tail))return {matched:false,rest:''};
    const rest=tail.replace(/^[\s，,。.!！?？、:：～~]+/u,'').trim();
    return {matched:true,rest:rest.replace(/[。？！?!]+$/u,'')};
  }
  function shortcut(text){
    // Only whole-day reads can skip the model. No arbitrary trailing text:
    // "明天安排一次会议" must still reach the semantic processor.
    const value=normalize(text).replace(/^(?:请问|请|麻烦)?(?:帮我|给我|我想)?/u,'');
    const followup=value.match(/^(?:那|那么)?(今天|明天|后天)(?:呢|呐)?$/u);
    if(followup)return {今天:'today',明天:'tomorrow',后天:'day_after_tomorrow'}[followup[1]];
    const read=/^(?:查看|看看|看|读|汇报|播报|说说|告诉我|查询|查|念)(?:一下|一遍)?/u;
    const question=value.replace(read,'').replace(/(?:呢|吧|啊)$/u,'').replace(/(?:怎[么麼]|咋)[样樣]$/u,'怎么样');
    // Full-day questions also work while the separate classifier is offline.
    // The entire utterance must match, never a time, edit or second request.
    const english=question.match(/^what(?:(?:s|is)(?:onmy(?:schedule|calendar)|myschedule(?:for)?)|doi(?:have(?:planned|scheduled)?|needtodo))(today|tomorrow)$/u);
    if(english)return english[1];
    const tasks=question.match(/^(?:我)?(今天|明天|后天)(?:我)?(?:接下来|下面|还)?(?:需要做什么|要(?:干|做)什么|该做什么|有(?:什么|哪些)(?:事情|事|任务)要做|有什么安排吗)$/u);
    if(tasks)return {今天:'today',明天:'tomorrow',后天:'day_after_tomorrow'}[tasks[1]];
    if(read.test(value)&&/^(?:我的)?(?:日程|日程安排|行程)$/u.test(question))return 'today';
    const match=question.match(/^(?:我)?(今天|明天|后天)(?:我)?(?:的)?(?:都)?(?:(?:有什么|有啥|有哪些|有没有)(?:日程安排|安排|日程|行程|事情|事|计划)?|空吗|怎么样|如何|(?:日程安排|安排|日程|行程)(?:是什么|怎么样|如何)?|有(?:安排|日程|行程|事)吗)$/u);
    return match?{今天:'today',明天:'tomorrow',后天:'day_after_tomorrow'}[match[1]]:null;
  }
  // Bypass an extra model round trip for clear changes and timed statements.
  // Everything else can be interpreted as a possible read, without giving
  // the classifier any write capability.
  function preferCalendarTools(text){
    const value=normalize(text);
    if(/改到|改成|改在|改期|修改|更改|推迟|延后|提前|挪到|调到|移到|撤销|取消|删掉|删除|新增|添加|新建|创建|记住|记下|记一|帮我记|安排一(?:个|场|节|次)|加一|提醒我|设置提醒|每周|每星期|每个星期/u.test(value))return true;
    // Match mixed-script Whisper output without changing the submitted text.
    const spoken=text.normalize('NFKC').replace(/\s/gu,'');
    if(/[?吗嗎呢啥哪谁誰]|[几幾][点點时時节節个個场場]|何[时時]|有[没沒]有|能不能|忙不忙|空不空|是不是|会不会|會不會|是否|什么|什麼|查|看看|汇报|匯報|告诉我|告訴我|怎么|怎麼|如何|有空|空闲|空閒|冲突|衝突/u.test(spoken))return false;
    return /[零一二两兩三四五六七八九十0-9][点點时時]|[0-9]{1,2}:[0-9]{2}|我要|我得|要去|要上|有一[节節个個次场場堂]|帮我安排|幫我安排/u.test(spoken);
  }
  // A display hint, never an instruction to write. Resolve in the calendar
  // time zone using the recording time, including when the reply crosses midnight.
  function previewDay(text,anchor,timezone){
    const days=text.match(/大后天|今天|明天|后天|昨天|前天|周[一二三四五六日天]|星期[一二三四五六日天]|\d+月\d+/gu)||[];
    const offset={今天:0,明天:1,后天:2}[days[0]];
    if(offset==null||new Set(days).size!==1||!timezone)return null;
    const localDate=new Intl.DateTimeFormat('sv-SE',{timeZone:timezone,year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(anchor));
    const date=new Date(localDate+'T12:00:00Z');date.setUTCDate(date.getUTCDate()+offset);
    return {day:date.toISOString().slice(0,10),word:days[0],label:(date.getUTCMonth()+1)+'月'+date.getUTCDate()+'日 · 周'+'日一二三四五六'[date.getUTCDay()]};
  }
  function committed(result){
    return (Array.isArray(result.actions)?result.actions:[]).filter(a=>['create','series','update','cancel','reminder'].includes(a.action));
  }
  function receipt(result){
    const actions=Array.isArray(result.actions)?result.actions:[];
    const changes=committed(result);
    if(changes.length){
      const first=changes[0];
      const title=first.status==='needs_clarification'?'还需确认时间。':
        changes.length>1?'已更新 '+changes.length+' 项。':
        {create:'已记入 Meridian。',series:'已添加重复日程。',update:'已更新日程。',cancel:'已取消日程。',reminder:'已设置提醒。'}[first.action];
      return {title,detail:[first.title,result.status==='error'?'部分处理未完成，请核对日程。':''].filter(Boolean).join('\n')};
    }
    if(result.status==='error')throw new Error(result.error||'理解请求失败。');
    if(actions.some(a=>a.action==='existing'))return {title:'日程已存在。',detail:'没有重复添加。'};
    if(!Array.isArray(result.actions))return {title:'未确认写入。',detail:'请在 Mac 的「对话动态」核对。'};
    return {title:'日程没有变更。',detail:result.result||'请补充事项和时间后再试。'};
  }
  class Presence {
    constructor(){this.reset();}
    reset(){this.first=true;this.clearTarget();}
    clearTarget(){this.candidate=null;this.frames=0;this.lastSeen=0;this.stable=false;}
    update(faces,now){
      if(faces.length>1){this.clearTarget();return {state:'multiple',target:null};}
      // Remember the search area across a blink. Never emit old coordinates.
      if(now-this.lastSeen>750)this.clearTarget();
      if(!faces.length)return {state:this.stable?'lost':'absent',target:null};
      const face=faces[0];this.lastSeen=now;
      if(!this.candidate||Math.hypot(face.x-this.candidate.x,face.y-this.candidate.y)>.2||
         face.size>this.candidate.size*1.8||face.size<this.candidate.size*.55){this.candidate={...face};this.frames=0;this.stable=false;}
      else for(const key of ['x','y','size'])this.candidate[key]=this.candidate[key]*.65+face[key]*.35;
      // Greet once on a single strong detection. After a gap, require a
      // second matching frame before resuming optional motion.
      this.frames++;this.stable=this.stable||this.first||this.frames>=2;this.first=false;
      return {state:this.stable?'present':'acquiring',target:this.stable?{...this.candidate}:null};
    }
  }
  class SpeechGate {
    constructor(onSegment){this.onSegment=onSegment;this.enabled=false;this.purpose='wake';this.reset();}
    reset(){this.chunks=[];this.count=0;this.voiced=0;this.silent=0;this.start=0;this.pre=[];this.preCount=0;}
    set(enabled,purpose=this.purpose){if(enabled!==this.enabled||purpose!==this.purpose)this.reset();this.enabled=enabled;this.purpose=purpose;}
    push(samples,timestamp,rate){
      if(!this.enabled)return;
      this.rate=rate;const step=Math.max(1,Math.round(rate*.02));
      for(let at=0;at<samples.length&&this.enabled;at+=step){
        const frame=samples.subarray(at,at+step),stamp=timestamp+at/rate*1000;
        const rms=Math.sqrt(frame.reduce((sum,x)=>sum+x*x,0)/frame.length),speech=rms>=.015;
        if(!this.count&&!speech){this.pre.push({samples:frame.slice(),stamp});this.preCount+=frame.length;while(this.preCount>rate*.2&&this.pre.length>1)this.preCount-=this.pre.shift().samples.length;continue;}
        if(!this.count){this.start=this.pre[0]?.stamp??stamp;for(const p of this.pre){this.chunks.push(p.samples);this.count+=p.samples.length;}this.pre=[];this.preCount=0;}
        this.chunks.push(frame.slice());this.count+=frame.length;this.voiced+=speech?frame.length:0;this.silent=speech?0:this.silent+frame.length;
        // A greeting can share the same clip as a complete spoken request.
        if(this.purpose!=='manual'&&(this.silent>=rate*2.5||this.count>=rate*30))this.flush();
      }
    }
    flush(){
      if(!this.count)return false;
      let segment=null;
      if(this.voiced>=this.rate*.24){
        // Preserve pauses inside a sentence. Don't upload the endpoint wait.
        const length=Math.min(this.rate*30,this.count-Math.max(0,this.silent-Math.round(this.rate*.25)));
        const samples=new Float32Array(length);let offset=0;
        for(const c of this.chunks){
          const part=c.subarray(0,length-offset);samples.set(part,offset);offset+=part.length;
          if(offset===length)break;
        }
        segment={samples,sampleRate:this.rate,recordedAt:new Date(this.start).toISOString(),purpose:this.purpose};
      }
      this.reset();if(segment)this.onSegment(segment);return !!segment;
    }
  }
  class API {
    constructor(token=''){this.token=token;this.lastSuccess=0;}
    async call(path,{method='GET',body,signal,timeout=12000,headers={},keepalive=false}={}){
      const abort=new AbortController(),cancel=()=>abort.abort();
      const timer=setTimeout(cancel,timeout);signal?.addEventListener('abort',cancel,{once:true});if(signal?.aborted)cancel();
      try{
        const response=await fetch('/api/'+path,{method,body,signal:abort.signal,headers:{...(this.token?{Authorization:'Bearer '+this.token}:{}),...headers},cache:'no-store',...(keepalive?{keepalive:true}:{})});
        let data;try{data=await response.json();}catch{
          throw Object.assign(new Error('节点没有返回有效数据（HTTP '+response.status+'）。'),{status:response.status});
        }
        if(!response.ok){
          const detail=typeof data?.detail==='string'?data.detail:'节点请求失败（HTTP '+response.status+'）。';
          throw Object.assign(new Error(detail),{status:response.status});
        }
        if(!abort.signal.aborted)this.lastSuccess=performance.now();
        return data;
      }catch(error){
        if(abort.signal.aborted&&!signal?.aborted)throw Object.assign(new Error('节点响应超时，请检查连接。'),{code:'timeout',transient:true});
        if(signal?.aborted)throw error;
        error.transient=!error.status||error.status>=500||error.status===408;
        throw error;
      }
      finally{clearTimeout(timer);signal?.removeEventListener('abort',cancel);}
    }
    json(path,body,options={}){return this.call(path,{...options,method:'POST',body:JSON.stringify(body),headers:{'Content-Type':'application/json'}});}
  }
  return {normalize,DEFAULT_WAKE,wakePhrase,wake,shortcut,preferCalendarTools,previewDay,committed,receipt,Presence,SpeechGate,API,desktopMac,builtInInput,openInput,openCamera,MAC_CAMERA};
});
