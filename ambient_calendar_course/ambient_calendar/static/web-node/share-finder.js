/* An explicit, in-memory grant for one Mac and one live camera session. */
(() => {
  'use strict';
  const path='web-node/finder/';
  function jpeg(source,session){
    // Take a snapshot of the detector's canvas before the next camera sample.
    let canvas=source;
    const scale=480/Math.max(source.width,source.height);
    if(scale<1){
      canvas=session.preview??=document.createElement('canvas');
      const width=Math.round(source.width*scale),height=Math.round(source.height*scale);
      if(canvas.width!==width)canvas.width=width;
      if(canvas.height!==height)canvas.height=height;
      canvas.getContext('2d').drawImage(source,0,0,canvas.width,canvas.height);
    }
    return new Promise((resolve,reject)=>{
      canvas.toBlob(blob=>{
        if(!blob||blob.type!=='image/jpeg'||blob.size>48000){resolve(null);return;}
        const reader=new FileReader();
        reader.onload=()=>resolve(reader.result);
        reader.onerror=reader.onabort=()=>reject(new Error('JPEG'));
        reader.readAsDataURL(blob);
      },'image/jpeg',.55);
    });
  }
  class Finder {
    constructor(api,button,deviceId,runId,live){
      this.api=api;this.button=button;this.deviceId=deviceId;this.runId=runId;this.live=live;
      this.code=null;this.session=null;this.pollMisses=0;
      button.addEventListener('click',()=>this.toggle());
      this.paint();
    }
    paint(){
      this.button.hidden=!this.code;
      this.button.textContent=this.session?'停止取景':this.code?'Mac 取景 · '+this.code:'Mac 取景';
      this.button.setAttribute('aria-pressed',String(!!this.session));
    }
    open(){
      if(!this.live()||this.watch)return;
      const watch=this.watch=new AbortController();
      const check=async()=>{
        if(!this.live()){this.close();return;}
        let code=null;
        try{
          const value=await this.api.call(path+'available',{signal:watch.signal,timeout:1600});
          if(typeof value?.code==='string'&&/^\d{4}$/.test(value.code))code=value.code;
          this.pollMisses=0;
        }catch(error){
          if(error.transient&&this.pollMisses++===0)return;
        }
        if(watch.signal.aborted)return;
        if(!this.live()){this.close();return;}
        if(code!==this.code||this.session&&this.session.run!==this.runId()){
          this.code=code;this.stop();
        }
      };
      this.timer=setInterval(check,2000);check();
    }
    close(){
      clearInterval(this.timer);
      this.watch?.abort();this.watch=null;
      this.code=null;this.stop();
    }
    revoke(share){
      if(share)this.api.json(path+'stop',{share},{keepalive:true,timeout:1500}).catch(()=>{});
    }
    stop(){
      const prior=this.session;this.session=null;
      if(prior?.preview)prior.preview.width=0;
      prior?.abort.abort();this.revoke(prior?.share);this.paint();
    }
    valid(session){
      if(this.session!==session)return false;
      if(!this.live()){this.close();return false;}
      if(this.runId()!==session.run){this.stop();return false;}
      return true;
    }
    async toggle(){
      if(this.session){this.stop();return;}
      if(!this.code||!this.live())return;
      const session=this.session={run:this.runId(),abort:new AbortController(),misses:0,sent:-Infinity};
      this.paint();
      try{
        // Let a late grant finish so a cancelled start can revoke its token.
        const {share}=await this.api.json(path+'start',
          {code:this.code,device_id:this.deviceId,run_id:session.run},{timeout:3000});
        if(typeof share!=='string'||!share)throw new Error('No grant');
        if(!this.valid(session)){this.revoke(share);return;}
        session.share=share;
      }catch{
        if(this.session===session){this.code=null;this.stop();}
      }
    }
    async frame(canvas,presence,capturedAt){
      const session=this.session;
      if(!session?.share||!this.valid(session)||session.busy||!canvas||!Number.isFinite(capturedAt))return;
      const now=performance.now();
      if(now-session.sent<250||capturedAt>now||now-capturedAt>500||capturedAt<=session.sent)return;
      session.busy=true;
      try{
        const image=await jpeg(canvas,session);
        if(!this.valid(session)||!image)return;
        const age=Math.round(performance.now()-capturedAt);
        if(age>500)return;
        const frame={share:session.share,image,presence:presence.state,target:presence.target??null,captured_ms:age};
        if(new Blob([JSON.stringify(frame)]).size>=64000)return;
        session.sent=performance.now();
        await this.api.json(path+'frame',frame,{signal:session.abort.signal,timeout:1600});
        session.misses=0;
      }catch(error){
        // A single dropped frame should not revoke the pairing. Never replay it.
        if(error.transient&&session.misses++===0)return;
        if(this.session===session){this.code=null;this.stop();}
      }finally{session.busy=false;}
    }
  }
  window.MeridianFinder=Finder;
})();
