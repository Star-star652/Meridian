/* This file is served only by the separate localhost preview. */
(() => {
  'use strict';
  localStorage.setItem('meridian.web.preferences',JSON.stringify({name:'模拟手机',camera:true,microphone:true,output:'simulation'}));
  sessionStorage.removeItem('meridian.web.token');
  let faces=0,x=.5,goal=.5,feed,automatic=false;
  window.MeridianVision=class {
    constructor(video,notify){this.notify=notify;this.tracker=new MeridianWebCore.Presence();}
    async start(){
      this.tracker.reset(); this.stream={};
      this.timer=setInterval(()=>{
        x+=Math.max(-.08,Math.min(.08,goal-x));
        const detections=[{x,y:.44,size:.25},{x:.2,y:.6,size:.15}].slice(0,faces);
        this.notify(this.tracker.update(detections,performance.now()));
        if(automatic&&phase()==='wake'){automatic=false;sample(.1);}
      },300);
    }
    stop(){this.stream=null;clearInterval(this.timer);}
  };
  window.AmbientBrowserAudio.openCapture=async callback=>{
    feed=callback;
    return {close(){feed=null;}};
  };
  function sample(value){
    const pcm=new Float32Array(22400);
    pcm.fill(value,0,9600);
    feed?.(pcm,Date.now(),16000);
  }
  const phase=()=>document.getElementById('screen').dataset.phase;
  const press=label=>[...document.querySelectorAll('#actions button')].find(button=>button.textContent===label)?.click();
  window.simulate=(action)=>{
    automatic=false;
    if(action==='run'){
      if(!['prepare','suspended','standby','wake','attention','uncertain','complete'].includes(phase()))return;
      if(phase()==='complete')document.getElementById('endSession').click();
      if(['prepare','suspended'].includes(phase()))press('开始使用');
      faces=1;goal=.63;automatic=true;
    }else if(action==='away'||action==='many')faces=action==='away'?0:2;
    else if(['left','right','center'].includes(action)){
      if(['prepare','suspended'].includes(phase()))press('开始使用');
      faces=1;goal={left:.25,right:.75,center:.5}[action];
    }else if(action==='speak')sample(.1);
    else if(action==='tomorrow')sample(.2);
    else if(action==='finish')press('结束');
  };
  const send=window.fetch.bind(window);
  window.fetch=async(path,options)=>{
    const response=await send(path,options);
    if(path==='/api/web-node/companion'&&response.ok){
      const result=await response.clone().json();
      if(parent!==window)parent.postMessage(result,location.origin);
    }
    return response;
  };
})();
