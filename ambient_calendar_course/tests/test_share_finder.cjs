/* Mock the camera canvas and Web Node. No real camera, network or timers. */
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
let now=1000,live=false,run='session',code=null,poll,delayedStart,delayedFrame,encode;
const requests=[],draws=[],snapshots=[];
const calls=name=>requests.filter(item=>item.path==='web-node/finder/'+name);
const api={
  async call(path,options){requests.push({path,options});return {code};},
  async json(path,body,options){
    requests.push({path,body,options});
    if(path.endsWith('/start'))return delayedStart||{share:'secret'};
    if(path.endsWith('/frame')&&delayedFrame)return delayedFrame;
    return {ok:true};
  }
};
const button={addEventListener(name,fn){assert.equal(name,'click');this.click=fn;},setAttribute(k,v){this[k]=v;}};
function canvas(width,height){
  return {width,height,
    getContext(){return {drawImage(...args){draws.push(args);}};},
    toBlob(done,format,quality){
      snapshots.push([this.width,this.height,format,quality]);
      if(encode)return encode(done);
      now+=8;done({type:format,size:10});
    }};
}
const ctx={window:{},performance:{now:()=>now},AbortController,Blob,
  setInterval(fn,ms){assert.equal(ms,2000);poll=fn;return 1;},clearInterval(){poll=null;},
  document:{createElement(name){assert.equal(name,'canvas');return canvas(0,0);}},
  FileReader:class{readAsDataURL(blob){this.result='data:image/jpeg;base64,'+'A'.repeat(Math.ceil(blob.size/3)*4);this.onload();}}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../ambient_calendar/static/web-node/share-finder.js'),'utf8'),ctx);
const finder=new ctx.window.MeridianFinder(api,button,'phone',()=>run,()=>live);
const sample=canvas(512,320),face={state:'present',target:{x:.8,y:.5,size:.3}};
(async()=>{
  finder.open();assert.equal(requests.length,0);
  live=true;finder.open();await tick();
  assert.equal(button.hidden,true);
  code='0421';await poll();
  assert.equal(button.textContent,'Mac 取景 · 0421');
  await finder.frame(sample,face,now);assert.equal(snapshots.length,0);
  await button.click();assert.equal(button.textContent,'停止取景');
  assert.deepEqual({...calls('start')[0].body},{code:'0421',device_id:'phone',run_id:'session'});
  await finder.frame(sample,face,now-30);
  assert.deepEqual(snapshots[0],[480,300,'image/jpeg',.55]);
  assert.equal(draws[0][0],sample);
  const first=calls('frame')[0].body;
  assert.equal(first.captured_ms,38);assert.equal(first.presence,face.state);
  assert.deepEqual(first.target,face.target);assert.match(first.image,/^data:image\/jpeg;base64,/);
  assert.equal(first.share,'secret');
  now+=249;await finder.frame(sample,face,now);assert.equal(snapshots.length,1);
  now+=20;
  let finish;
  delayedFrame=new Promise(resolve=>{finish=resolve;});
  const upload=finder.frame(canvas(240,320),{state:'absent'},now);await tick();
  assert.equal(calls('frame')[1].body.target,null);
  now+=500;await finder.frame(sample,face,now);assert.equal(calls('frame').length,2);
  code='1234';await poll();
  assert.equal(calls('frame')[1].options.signal.aborted,true);
  assert.equal(calls('stop')[0].body.share,'secret');
  assert.equal(button.textContent,'Mac 取景 · 1234');
  finish();await upload;delayedFrame=null;
  await finder.frame(sample,face,now);assert.equal(calls('frame').length,2);
  run=null;await button.click();assert.equal(calls('start').at(-1).body.run_id,null);
  await finder.frame(sample,face,now-501);await finder.frame(sample,face,undefined);
  encode=done=>done({type:'image/jpeg',size:47999});
  await finder.frame(sample,face,now);
  assert.equal(calls('frame').length,2,'over-budget JSON and stale samples are dropped');
  encode=done=>{finish=done;};
  const encoding=finder.frame(sample,face,now);
  await button.click();finish({type:'image/jpeg',size:12});await encoding;
  assert.equal(calls('frame').length,2,'stop cancels a pending encode');
  delayedStart=new Promise(resolve=>{finish=resolve;});
  const opening=button.click();finder.close();finish({share:'late'});await opening;
  assert.equal(calls('stop').at(-1).body.share,'late');
  assert.equal(button.hidden,true);assert.equal(poll,null);
  delayedStart=null;finder.open();await tick();await finder.frame(sample,face,now);
  assert.equal(calls('frame').length,2,'no sharing on restart');
  await button.click();code=null;await poll();assert.equal(button.hidden,true);
  assert.equal(calls('stop').length,4);
  code='2222';await poll();await button.click();
  live=false;await finder.frame(sample,face,now);
  assert.equal(button.hidden,true);assert.equal(calls('stop').length,5);
  console.log('Mac finder sharing tests passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
