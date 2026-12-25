/* Viewer only. No camera, recording, or actuator API on this page. */
(() => {
  'use strict';
  let ticket=location.hash.slice(1);
  if(ticket)history.replaceState(null,'',location.pathname);
  const key='meridian.finder.viewer', lifetime=1400, edge=.30;
  const $=id=>document.getElementById(id);
  const directions={off:'未开启',planning:'规划中',waiting:'等待 DeepSeek 连接',unavailable:'不可用',hold:'保持',
    right:'↻ 顺时针 −45°',left:'↺ 逆时针 +45°',center:'居中 0°',idle:'等待'};
  const presence={absent:'未入镜',multiple:'多人入镜',lost:'暂时离开',acquiring:'确认中',present:'单人入镜'};
  const receiverStates={offline:'底座未接手',preview:'仅预览方向',waiting:'底座等待接手',
    ready:'底座已接手',settling:'等待稳定',sent:'已发目标',moving:'底座转动中',arrived:'底座到位反馈',unknown:'底座状态未知'};
  let token='',code='',seq=0,paused=false,request=null,retry,expiry,receiverExpiry;

  // This is receiver feedback, independent of both the camera and its intent.
  function feedback(value){
    clearTimeout(receiverExpiry);
    const state=Object.hasOwn(receiverStates,value?.state)?value.state:'unknown';
    const angle=value?.j1_mdeg;
    const valid=['ready','settling','sent','moving','arrived'].includes(state)&&Number.isSafeInteger(angle);
    const label=receiverStates[state]+(valid?' · J1 '+(angle>0?'+':'')+(angle/1000).toFixed(3)+'°':'');
    const element=$('receiver');
    if(element.textContent!==label)element.textContent=label;
    element.dataset.state=state;
    // An idle viewer long-polls for 1.5 s. Do not retain a last-known status indefinitely.
    if(state!=='unknown')receiverExpiry=setTimeout(feedback,2500);
  }

  function remember(value){
    try{if(value)sessionStorage.setItem(key,value);else sessionStorage.removeItem(key);}catch{}
  }
  function clear(){
    clearTimeout(expiry);
    const canvas=$('picture');
    canvas.hidden=true;canvas.width=0;
    $('status').hidden=true;$('waiting').hidden=false;
    $('direction').textContent=$('position').textContent='';
  }
  function pairing(value){
    if(code===value||!/^\d{4}$/.test(value))return;
    code=value;$('title').textContent=code;$('title').className='code';
    const button=document.createElement('em');
    button.textContent='「Mac 取景 · '+code+'」';
    $('message').replaceChildren('在手机打开网页节点，点「开始使用」，再轻点底部',button,'。');
  }
  function paint(image,frame){
    const canvas=$('picture');
    const scale=Math.min(4,1920/Math.max(image.naturalWidth,image.naturalHeight));
    const w=canvas.width=Math.round(image.naturalWidth*scale);
    const h=canvas.height=Math.round(image.naturalHeight*scale);
    const ctx=canvas.getContext('2d'),unit=Math.max(1,Math.min(w,h)/480);
    ctx.save();ctx.translate(w,0);ctx.scale(-1,1);ctx.drawImage(image,0,0,w,h);ctx.restore();
    ctx.lineWidth=unit;ctx.strokeStyle='rgba(255,255,255,.85)';
    ctx.shadowColor='rgba(0,0,0,.6)';ctx.shadowBlur=unit*2;
    ctx.setLineDash([5*unit,5*unit]);ctx.beginPath();
    for(const x of [edge,1-edge]){ctx.moveTo(x*w,0);ctx.lineTo(x*w,h);}
    ctx.stroke();
    let label=presence[frame.presence]||presence.absent;
    const face=frame.target,visible=frame.presence==='present'&&face&&
      [face.x,face.y,face.size].every(n=>Number.isFinite(n)&&n>=0&&n<=1)&&face.size>0;
    if(visible){
      // The input is unmirrored. Reflect x once, leave the physical intent alone.
      const side=face.size*Math.min(w,h),x=(1-face.x)*w,y=face.y*h;
      ctx.setLineDash([]);ctx.lineWidth=2*unit;ctx.strokeStyle='#ff985d';
      ctx.strokeRect(x-side/2,y-side/2,side,side);
      label+=' · '+(face.x>1-edge?'画面左侧':face.x<edge?'画面右侧':'画面中央');
    }
    $('position').textContent=label;
    $('direction').textContent=directions[frame.base]||'等待';
    $('status').dataset.present=String(!!visible);
    $('waiting').hidden=true;$('status').hidden=false;canvas.hidden=false;
  }
  async function display(frame,signal,received){
    if(!frame||!Number.isFinite(frame.age_ms)||frame.age_ms<0||frame.age_ms>=lifetime||
       !frame.image?.startsWith('data:image/jpeg;base64,'))return;
    const image=new Image();image.src=frame.image;
    await image.decode();
    const remaining=lifetime-frame.age_ms-(performance.now()-received);
    if(signal.aborted||paused||document.hidden||remaining<=0)return;
    paint(image,frame);
    clearTimeout(expiry);expiry=setTimeout(clear,remaining);
  }
  function pause(){
    paused=true;clearTimeout(retry);request?.abort();request=null;clear();feedback();
  }
  function end(message){
    pause();token='';code='';remember('');
    $('stop').hidden=$('receiver').hidden=true;$('title').className='';$('title').textContent='取景已结束';
    $('message').textContent=message;
  }
  const headers=()=>({Authorization:'Bearer '+token});
  async function stop(){
    const auth=headers();
    end('');
    try{
      const response=await fetch('/viewfinder/live',{method:'DELETE',headers:auth,cache:'no-store',keepalive:true});
      if(!response.ok&&response.status!==401)throw new Error();
    }catch{$('message').textContent='本机已停止，未能确认节点已断开。';}
  }
  async function poll(){
    if(!token||request||paused||document.hidden)return;
    const controller=new AbortController();
    request=controller;
    const timeout=setTimeout(()=>controller.abort(),6000);
    let delay=0;
    try{
      const response=await fetch('/viewfinder/live?after='+seq,{
        headers:headers(),cache:'no-store',signal:controller.signal});
      if(controller.signal.aborted)return;
      if(response.status===401){end('请重新打开取景窗。');return;}
      if(!response.ok)throw new Error();
      const received=performance.now(),data=await response.json();
      if(controller.signal.aborted)return;
      pairing(data.code);
      feedback(data.receiver);
      if(Number.isSafeInteger(data.seq)&&data.seq>seq){
        seq=data.seq;
        if(data.frame)await display(data.frame,controller.signal,received);
        else clear();
      }else delay=80; // An unchanged sequence cannot refresh an old picture.
    }catch{
      if(request===controller){feedback();clear();}
      delay=800;
    }
    finally{
      clearTimeout(timeout);
      if(request===controller){
        request=null;retry=setTimeout(poll,delay);
      }
    }
  }
  function resume(){
    if(document.hidden)return;
    paused=false;clearTimeout(retry);poll();
  }
  document.addEventListener('DOMContentLoaded',async()=>{
    $('stop').addEventListener('click',stop);
    document.addEventListener('visibilitychange',()=>document.hidden?pause():resume());
    window.addEventListener('pagehide',pause);
    window.addEventListener('offline',()=>{request?.abort();feedback();clear();});
    window.addEventListener('pageshow',resume);
    try{
      if(ticket){
        remember('');
        const pending=fetch('/viewfinder/claim',{method:'POST',headers:{'Content-Type':'application/json'},
          cache:'no-store',body:JSON.stringify({ticket:decodeURIComponent(ticket)})});
        ticket='';
        const response=await pending;
        if(!response.ok)throw new Error();
        const data=await response.json();
        if(typeof data.token!=='string'||!/^\d{4}$/.test(data.code))throw new Error();
        token=data.token;remember(token);pairing(data.code);
      }else token=sessionStorage.getItem(key);
      if(!token)throw new Error();
      $('stop').hidden=false;poll();
    }catch{end('请重新打开取景窗。');}
  },{once:true});
})();
