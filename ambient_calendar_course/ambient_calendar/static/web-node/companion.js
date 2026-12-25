/* Screen gestures, audio and optional live camera tracking are independent. */
(() => {
  'use strict';
  const MAX_POSITIONS=3;
  class Companion {
    constructor(api,device,run,camera,svg,onError,output='simulation',{baseFollow=false,onBaseState=()=>{},heartbeatStatus=false}={}){
      this.api=api; this.svg=svg; this.camera=camera; this.onError=onError;
      this.output=output;
      this.baseFollow=camera&&baseFollow===true;
      this.onBaseState=onBaseState;this.syncSeq=0;this.clocks=[];
      this.heartbeatStatus=heartbeatStatus;this.policyStamp=0;
      this.rtt=this.scan=this.follow=null;this.detected=this.submitted=0;
      this.identity={device_id:device,run_id:run}; this.seq=0; this.generation=0;
      this.ready=Promise.resolve(); this.closed=false; this.inFlight=0; this.reordered=0;
      this.positions=new Map();this.holding=false;this.motion=null;
      this.acquired=false;this.tracking=false;this.lastAck=0;this.holdTimer=null;
    }
    calibrate(server,start){
      if(!this.baseFollow||this.closed||!Number.isSafeInteger(server)||server<=0)return;
      const received=performance.now(),rtt=received-start;
      if(!Number.isFinite(rtt)||rtt<0)return;
      this.rtt=Math.min(60000,Math.ceil(rtt));
      // Both responses come from the same Orin clock. Include the entire
      // return leg in frame age; a slow reply cannot renew a good sample.
      if(rtt<=250){
        this.clocks=this.clocks.filter(c=>received-c.at<=15000&&c.rtt<rtt);
        this.clocks.push({at:received,rtt,offset:server-received});
      }
    }
    clock(now){
      while(this.clocks.length&&now-this.clocks[0].at>15000)this.clocks.shift();
      return this.clocks[0];
    }
    health(){
      return {synced:!!this.clock(performance.now()),rtt_ms:this.rtt,scan_ms:this.scan,
        detected:this.detected,submitted:this.submitted};
    }
    receipt(result){
      if(this.closed||!this.baseFollow||!result.base_state)return;
      const stamp=result.server_ms;
      if(!Number.isSafeInteger(stamp)||stamp<this.policyStamp)return;
      this.policyStamp=stamp;
      if(typeof result.receiver_online==='boolean')this.receiverOnline=result.receiver_online;
      if(Number.isFinite(result.policy_ms))this.policyMs=result.policy_ms;
      this.policyState=result.base_state;this.policySource=result.base_source||null;
      this.onBaseState(result.base_state);
    }
    followLabel(){
      const now=performance.now();
      if(this.receiverOnline===false)return '策略已就绪 · 底座未接手';
      if(!this.clock(now))return this.rtt>250?'跟随暂停 · 网络慢':'跟随校时中';
      if(!this.tracking)return this.scan>200?'跟随暂停 · 检测慢':'等待人脸';
      if(!this.follow||now-this.ackAt>1000)return '等待方向回执';
      if(now-this.ackAt<400&&this.follow.reason!=='no_receiver'){
        if(this.motion==='moving')return '正在转动';
        if(this.motion==='arrived')return '已到位';
        if(this.motion==='sent')return '底座已接收目标';
        if(this.motion==='waiting')return '等待稳定方向';
        if(this.motion==='settling')return '底座等待姿态稳定';
        if(this.motion==='ready'&&this.follow.reason==='sent')return '方向已送达';
      }
      return ({waiting:'等待人脸',cooldown:'等待稳定',stale:'跟随暂停 · 位置已过期',
        policy_hold:'保持位置',no_receiver:'底座未接手',sent:'等待底座反馈',off:'跟随已结束'
      })[this.follow.reason]||'等待方向回执';
    }
    async send(event,fields={},signal){
      if(this.closed)throw new DOMException('已结束','AbortError');
      const generation=this.generation,seq=++this.seq,start=performance.now();
      const result=await this.api.json('web-node/companion',
        {...this.identity,seq,event,...fields},{signal,keepalive:this.baseFollow&&event==='close',
          timeout:event==='play'?35000:event==='report'?18000:event==='seen'?1600:5000});
      if(this.closed||generation!==this.generation||signal?.aborted)throw new DOMException('已取消','AbortError');
      if(result.mode!==this.output)throw new Error('节点输出未就绪。');
      if(this.baseFollow&&event==='seen'&&seq<=this.syncSeq)return result;
      if(this.baseFollow&&seq>this.syncSeq){
        this.syncSeq=seq;
        this.calibrate(result.server_ms,start);
        if(result.follow){
          this.follow=result.follow;this.ackAt=performance.now();
          this.motion=this.ackAt-start<=300?result.motion:null;
        }
        this.receipt(result);
      }
      if(result.plan)this.svg.dataset.glance=result.plan.glance;
      for(const command of result.commands){
        // Older relays labeled character gestures as simulated arm events.
        if(command.device!=='screen'&&command.device!=='arm')continue;
        if(['nod','tilt'].includes(command.action)){
          clearTimeout(this.gesture);this.svg.dataset.gesture=command.action;
          this.gesture=setTimeout(()=>{this.svg.dataset.gesture='';},680);
        }
      }
      return result;
    }
    async open(){
      const generation=this.generation;
      await this.send('open',{camera:this.camera,...(this.output==='orin'?{output:'orin'}:{}),...(this.baseFollow?{base_follow:true}:{})});
      if(this.closed||generation!==this.generation)return;
      this.timer=setInterval(()=>{
        if(!this.tracking&&!this.holdTimer&&(this.active||this.acquired||this.baseFollow)
            &&(!this.baseFollow||!this.inFlight))this.pulse('keepalive');
      },2000);
    }
    pulse(event,fields={}){
      // Positions are disposable. They must never block activation or speech.
      if(this.closed||(!this.baseFollow&&this.inFlight>=2))return;
      if(this.baseFollow&&event==='keepalive'){
        if(this.holding)return;
        this.holding=true;
      }
      const generation=this.generation,seq=this.seq+1;
      this.inFlight++;
      const wasActive=this.active;
      const position=this.baseFollow&&event==='seen'?new AbortController():null;
      if(position)this.positions.set(position,performance.now());
      this.send(event,fields,position?.signal).then(ack=>{
        if(generation!==this.generation||seq<=this.lastAck)return;
        this.lastAck=seq;this.reordered=0;
        if(wasActive&&['expired','wake'].includes(ack.stage))
          this.onError(new Error('模拟输出会话已过期。'));
      }).catch(error=>{
        if(this.closed||position?.signal.aborted||generation!==this.generation||seq<this.lastAck||error.transient)return;
        if(error.status===409&&seq<this.seq&&++this.reordered<=2)return;
        this.onError(error);
      }).finally(()=>{
        if(position)this.positions.delete(position);
        if(generation===this.generation){
          this.inFlight--;
          if(event==='keepalive')this.holding=false;
        }
      });
    }
    seen(target,capturedAt){
      if(!this.camera||!target||this.closed)return;
      // A local sighting permits the spoken interaction even when the link
      // cannot deliver fresh coordinates. Only calibrated frames go to J1.
      this.acquired=true;
      const now=performance.now();
      let clock;
      if(this.baseFollow){
        this.detected++;
        this.scan=Number.isFinite(capturedAt)&&capturedAt<=now?Math.min(60000,Math.ceil(now-capturedAt)):null;
        if(!Number.isFinite(capturedAt)||capturedAt>now||now-capturedAt>200||
           (this.lastSample!=null&&capturedAt<=this.lastSample)){
          this.hold();return;
        }
        this.lastSample=capturedAt;
        // Keep audio and local detection live. Don't fill a weak link with
        // positions that cannot be used or with duplicate clock probes.
        if(this.heartbeatStatus&&(this.policyState!=='ready'||this.receiverOnline===false)){
          this.hold();return;
        }
        clock=this.clock(now);
        if(!clock){
          if(this.tracking)this.hold();
          else if(!this.heartbeatStatus&&!this.inFlight&&(this.probedAt==null||now-this.probedAt>=500)){
            this.probedAt=now;this.pulse('keepalive');
          }
          return;
        }
      }
      clearTimeout(this.holdTimer);this.holdTimer=null;
      if(!this.baseFollow)this.tracking=true;
      const scale=this.svg.dataset.glance==='head'?14:9;
      this.svg.style.setProperty('--look-x',(target.x-.5)*scale+'px');
      this.svg.style.setProperty('--look-y',(target.y-.5)*scale+'px');
      // At 10 Hz, a 200 ms round trip must not halve the sample rate.
      // Limit concurrent writes, never enqueue a missed position. A HOLD
      // is an ordering barrier so a new sighting cannot overtake it.
      if(this.baseFollow){
        for(const [request,start] of this.positions){
          if(now-start<300)continue;
          request.abort();this.positions.delete(request);
        }
        if(this.holding||this.positions.size>=MAX_POSITIONS||
           (this.lastSentCapture!=null&&capturedAt-this.lastSentCapture<90))return;
        this.lastSentCapture=capturedAt;
      }else if((this.sentAt!=null&&now-this.sentAt<480)||this.inFlight>=2)return;
      if(!this.tracking)this.follow=null;
      this.sentAt=now;this.tracking=true;
      if(this.baseFollow)this.submitted++;
      this.pulse('seen',this.baseFollow?{target,captured_at_ms:Math.floor(clock.offset+capturedAt)}:{target});
    }
    cancelPositions(){
      for(const request of this.positions.keys())request.abort();
      this.positions.clear();this.motion=null;
    }
    hold(){
      if(!this.tracking)return;
      this.tracking=false;
      this.svg.style.setProperty('--look-x','0px');this.svg.style.setProperty('--look-y','0px');
      if(this.baseFollow){
        this.cancelPositions();this.pulse('keepalive');return;
      }
      // No coordinates are sent during a gap. A blink must not alternate
      // hold/attend commands. The independent server watchdog also stops motion.
      this.holdTimer=setTimeout(()=>{
        this.holdTimer=null;
        if(!this.tracking&&!this.closed)this.pulse('keepalive');
      },700);
    }
    activate(){
      const generation=this.generation;
      this.ready=this.ready.then(()=>{
        if(generation!==this.generation)throw new DOMException('已取消','AbortError');
        return this.send('activate',{acquired:this.acquired}).then(()=>{this.active=true;});
      });
      this.ready.catch(error=>{if(generation===this.generation)this.onError(error);});
    }
    async report(day,recorded_at,processor,signal){
      await this.ready;
      if(signal.aborted)throw new DOMException('已取消','AbortError');
      return this.send('report',{day,recorded_at,processor},signal);
    }
    interrupt(reason){
      this.cancelPositions();this.holding=false;
      this.generation++;this.inFlight=0;this.reordered=0;this.ready=Promise.resolve();
      if(reason!=='pause'){
        clearTimeout(this.holdTimer);this.holdTimer=null;
        this.tracking=false;this.active=false;
        if(reason==='close'||reason==='lost'||reason==='multiple')this.acquired=false;
        this.svg.style.setProperty('--look-x','0px');this.svg.style.setProperty('--look-y','0px');
      }
      clearTimeout(this.gesture);this.svg.dataset.gesture='';
      const pending=this.send(reason).catch(()=>null);
      if(reason==='close'){this.closed=true;clearInterval(this.timer);}
      return pending;
    }
  }
  window.MeridianCompanion=Companion;
})();
