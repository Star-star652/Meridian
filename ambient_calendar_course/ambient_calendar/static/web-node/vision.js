/* Local face detection only. No detector upload, embeddings or identity. */
(function(root){'use strict';
  const asset=name=>'/static/web-node/vendor/mediapipe-1.5.0/'+name;
  async function loadDetector(signal){
    // The local server serves static files as-is. Only download the compressed
    // runtime after camera permission, never in the service worker's install.
    // The source distribution includes pico.js and an optional local model.
    // Avoid loading the larger runtime until the installed model is available.
    const model=await fetch(asset('blaze_face_short_range.tflite'),{signal,cache:'force-cache'});
    if(!model.ok)throw new Error('Optional face model not installed');
    const [{FaceDetector},binary]=await Promise.all([
      import(asset('vision_bundle.mjs')),
      fetch(asset('vision_wasm_internal.wasm.gz'),{signal,cache:'force-cache',priority:'low'})
    ]);
    if(!binary.ok||!model.ok)throw new Error('MediaPipe assets unavailable');
    const [wasm,weights]=await Promise.all([
      new Response(binary.body.pipeThrough(new DecompressionStream('gzip'))).arrayBuffer(),
      model.arrayBuffer()
    ]);
    if(signal.aborted)return;
    const url=URL.createObjectURL(new Blob([wasm],{type:'application/wasm'}));
    try{
      return await FaceDetector.createFromOptions({
        wasmLoaderPath:asset('vision_wasm_internal.js'),wasmBinaryPath:url
      },{baseOptions:{modelAssetBuffer:new Uint8Array(weights),delegate:'CPU'},
        runningMode:'VIDEO',minDetectionConfidence:.5,minSuppressionThreshold:.3});
    }finally{URL.revokeObjectURL(url);}
  }
  function release(detector){try{detector?.close();}catch{/* A lost GPU context can also fail on close. */}}
  function boxes(detections,w,h){
    // Never discard a second detection to manufacture a single-person frame.
    if(detections.length>1)return [null,null];
    if(!detections.length)return [];
    const b=detections[0].boundingBox;
    if(!b||!(b.width>0&&b.height>0))return [];
    const x=(b.originX+b.width/2)/w,y=(b.originY+b.height/2)/h;
    if(!(x>=0&&x<=1&&y>=0&&y<=1))return [];
    return [{x,y,size:Math.min(1,Math.max(b.width,b.height)/Math.min(w,h))}];
  }
  // Always scan the whole frame for other people. If a normal scan misses,
  // search the previous face's neighbourhood at finer steps on THIS image.
  function detect(image,classify,previous){
    const {pixels,ncols:w,nrows:h}=image,side=Math.min(w,h);
    const scan=(area,minsize,maxsize,shiftfactor,scalefactor)=>{
      const raw=root.pico.run_cascade(area,classify,{shiftfactor,minsize,maxsize,scalefactor});
      return root.pico.cluster_detections(raw,.2).filter(face=>face[3]>=50);
    };
    const normalize=([r,c,s],left=0,top=0)=>({x:(left+c)/w,y:(top+r)/h,size:s/side});
    const faces=scan(image,Math.max(32,Math.round(side/8)),side,.12,1.15).map(face=>normalize(face));
    if(faces.length||!previous)return faces;
    const size=previous.size*side,x=previous.x*w,y=previous.y*h;
    const left=Math.max(0,Math.floor(x-size)),top=Math.max(0,Math.floor(y-size));
    const ncols=Math.min(w,Math.ceil(x+size))-left,nrows=Math.min(h,Math.ceil(y+size))-top;
    const crop={pixels:pixels.subarray(top*w+left),ncols,nrows,ldim:w};
    return scan(crop,Math.max(28,size*.74),Math.min(ncols,nrows,size*1.32),.065,1.08)
      .filter(([r,c])=>Math.hypot(c+left-x,r+top-y)<size*.38).map(face=>normalize(face,left,top));
  }
  class Vision {
    constructor(video,onPresence,onError){this.video=video;this.onPresence=onPresence;this.onError=onError;this.tracker=new root.MeridianWebCore.Presence();this.generation=0;}
    get engine(){return this.detector?'MediaPipe':this.stream?'pico.js':null;}
    async upgrade(generation,signal,load=loadDetector){
      if(!root.WebAssembly||!root.DecompressionStream)return;
      let detector;
      try{detector=await load(signal);}catch{return;} // pico is already sampling.
      if(!detector)return;
      if(signal.aborted||generation!==this.generation){release(detector);return;}
      this.detector=detector;
    }
    mediaFaces(width,height,now){
      const side=Math.min(width,height),stamp=Math.floor(now);
      const scan=(frame,time)=>boxes(this.detector.detectForVideo(frame,time).detections,frame.width,frame.height);
      const full=scan(this.canvas,stamp);
      if(full.length>1||width===height||full[0]?.size>=.28)return full;
      // Letterboxing shrinks small faces. Try the centre square on the same
      // frame. Both passes share the original capture time outside MediaPipe.
      const left=Math.floor((width-side)/2),top=Math.floor((height-side)/2);
      const crop=this.crop||(this.crop=document.createElement('canvas'));
      if(crop.width!==side||crop.height!==side)crop.width=crop.height=side;
      crop.getContext('2d').drawImage(this.canvas,left,top,side,side,0,0,side,side);
      const zoom=scan(crop,stamp+1);
      if(zoom.length>1)return zoom;
      if(!zoom.length)return full;
      const hit={x:(zoom[0].x*side+left)/width,y:(zoom[0].y*side+top)/height,size:zoom[0].size};
      if(!full.length)return [hit];
      const distance=Math.hypot((full[0].x-hit.x)*width,(full[0].y-hit.y)*height);
      return distance>side*Math.max(hit.size,full[0].size)?[full[0],hit]:full;
    }
    async start(cameraId='',follow=false){
      if(!root.isSecureContext||!navigator.mediaDevices?.getUserMedia)throw new Error('相机需要 HTTPS。请在 iPad 的 Safari 打开节点的安全地址。');
      const generation=++this.generation;let stream;
      try{
        const abort=new AbortController();this.abort=abort;
        const timer=setTimeout(()=>abort.abort(),20000);
        let response;
        try{response=await fetch('/static/web-node/vendor/facefinder',{cache:'force-cache',signal:abort.signal});}
        finally{clearTimeout(timer);}
        if(!response.ok)throw new Error('人脸检测资源未就绪。');const model=await response.arrayBuffer();
        if(generation!==this.generation)return;
        stream=await root.MeridianWebCore.openCamera(cameraId,abort.signal);
        if(generation!==this.generation){stream.getTracks().forEach(t=>t.stop());return;}
        this.stream=stream;this.video.srcObject=stream;await this.video.play();
        this.classify=root.pico.unpack_cascade(new Int8Array(model));
        if(generation!==this.generation)return;
        this.canvas=document.createElement('canvas');this.canvas.width=320;this.canvas.height=240;
        this.context=this.canvas.getContext('2d',{willReadFrequently:true});this.tracker.reset();this.lastTime=null;
        stream.getVideoTracks().forEach(track=>track.addEventListener('ended',()=>{if(generation===this.generation){this.stop();this.onError(new Error('相机已停止，请重新开始会话。'));}}));
        stream.getVideoTracks().forEach(track=>track.addEventListener('mute',()=>{if(generation===this.generation){this.stop();this.onError(new Error('相机被系统暂停，请重新开始会话。'));}}));
        const step=()=>{
          if(generation!==this.generation)return;
          const start=performance.now();
          try{this.sample(start);}catch(error){this.stop();this.onError(error);return;}
          const elapsed=performance.now()-start;
          this.timer=setTimeout(step,follow?Math.max(20,100-elapsed):Math.max(80,250-elapsed));
        };step();
        if(generation===this.generation)void this.upgrade(generation,abort.signal);
      }catch(error){stream?.getTracks().forEach(t=>t.stop());if(generation===this.generation){this.stop();throw error;}}
    }
    sample(now=performance.now()){
      const {videoWidth:w,videoHeight:h,currentTime}=this.video;
      if(this.video.readyState<2||!w||!h||currentTime===this.lastTime)return;
      this.lastTime=currentTime;
      const scale=Math.min(320/Math.min(w,h),512/Math.max(w,h),1);
      const width=Math.round(w*scale),height=Math.round(h*scale);
      if(this.canvas.width!==width)this.canvas.width=width;
      if(this.canvas.height!==height)this.canvas.height=height;
      this.context.drawImage(this.video,0,0,width,height);
      let faces=[];
      if(this.detector){
        try{faces=this.mediaFaces(width,height,now);}catch{
          release(this.detector);this.detector=null;
        }
      }
      // No predicted positions. Even a rescue scan must find a face on this frame.
      if(!faces.length)faces=this.picoFaces(width,height,now);
      this.onPresence(this.tracker.update(faces,now),now);
    }
    picoFaces(width,height,now){
      const rgba=this.context.getImageData(0,0,width,height).data,pixels=new Uint8Array(width*height);
      for(let i=0;i<pixels.length;i++)pixels[i]=(rgba[i*4]*2+rgba[i*4+1]*7+rgba[i*4+2])/10;
      const recent=now-this.tracker.lastSeen<=750?this.tracker.candidate:null;
      return detect({pixels,nrows:height,ncols:width,ldim:width},this.classify,recent);
    }
    stop(){
      this.generation++;this.abort?.abort();clearTimeout(this.timer);
      release(this.detector);this.detector=null;this.crop=null;
      this.stream?.getTracks().forEach(t=>t.stop());this.stream=null;this.video.srcObject=null;this.tracker.reset();
    }
  }
  root.MeridianVision=Vision;
})(window);
