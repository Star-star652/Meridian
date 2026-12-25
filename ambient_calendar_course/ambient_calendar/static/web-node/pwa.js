/* Browser chrome is controlled by the browser. A standalone launch also
   works where native full-screen requests are unavailable. */
if('serviceWorker' in navigator&&isSecureContext){
  navigator.serviceWorker.register('/web-node/sw.js',{scope:'/web-node/'}).catch(()=>{});
}
(() => {
  const root=document.documentElement,screen=document.getElementById('screen');
  const button=document.getElementById('toggleDisplay'),hint=document.getElementById('displayHint');
  if(!button||!hint)return;
  const standalone=navigator.standalone===true||window.matchMedia?.('(display-mode: standalone)').matches;
  const isNative=()=>!!(document.fullscreenElement||document.webkitFullscreenElement);
  let hideHint;
  function display(enabled){
    clearTimeout(hideHint);hint.hidden=true;
    screen.dataset.immersive=String(enabled);
    button.setAttribute('aria-pressed',String(enabled));
    button.title=enabled?'退出全屏':'全屏';
    button.setAttribute('aria-label',button.title);
  }
  function fallback(){
    if(screen.dataset.immersive!=='true'||standalone)return;
    hint.textContent=/iPhone|iPad|iPod/.test(navigator.userAgent)||navigator.standalone===false?
      '要隐藏 Safari 工具栏，请点「共享」→「添加到主屏幕」，再从图标打开。':'已隐藏网页页眉。浏览器工具栏可在浏览器菜单中隐藏。';
    hint.hidden=false;hideHint=setTimeout(()=>{hint.hidden=true;},6500);
  }
  button.hidden=false;
  button.addEventListener('click',async()=>{
    if(screen.dataset.immersive==='true'||isNative()){
      display(false);
      if(isNative()){
        try{await (document.exitFullscreen||document.webkitExitFullscreen).call(document);}
        catch{display(isNative());}
      }
      return;
    }
    display(true);
    if(standalone)return;
    try{
      if(root.requestFullscreen&&document.fullscreenEnabled!==false)await root.requestFullscreen({navigationUI:'hide'});
      else if(root.webkitRequestFullscreen&&document.webkitFullscreenEnabled!==false)await root.webkitRequestFullscreen();
      else fallback();
    }catch{fallback();}
  });
  for(const event of ['fullscreenchange','webkitfullscreenchange'])document.addEventListener(event,()=>display(isNative()));
  document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!isNative()&&!document.querySelector('dialog[open]'))display(false);});
})();
