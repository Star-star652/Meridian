/* The approved folded character and its continuous logo transition. */
(function(root){'use strict';
  function mount(svg){
    const get=name=>svg.querySelector('[data-part="'+name+'"]');
    const body=get('body'),clip=get('clip'),meridian=get('meridian'),sun=get('sun'),eyes=get('eyes'),character=get('character'),plate=get('plate'),feet=get('feet'),leftFoot=get('leftFoot'),rightFoot=get('rightFoot'),ground=get('ground');
    const reduceMotion=matchMedia('(prefers-reduced-motion: reduce)');
  const clamp = value => Math.min(1, Math.max(0, value));
  const ease = value => { const t = clamp(value); return t * t * (3 - 2 * t); };
  const stage = (value, start, end) => ease((value - start) / (end - start));
  const mix = (a, b, t) => a + (b - a) * t;
  const mixPoint = (a, b, t) => [mix(a[0], b[0], t), mix(a[1], b[1], t)];
  const format = point => point.map(value => value.toFixed(4)).join(',');
  const line = (a, b) => [mixPoint(a,b,1/3), mixPoint(a,b,2/3), b];
  const curve = (cx,cy,rx,ry,a,b) => {
    const p0 = [cx + rx * Math.cos(a), cy + ry * Math.sin(a)];
    const p1 = [cx + rx * Math.cos(b), cy + ry * Math.sin(b)];
    const k = 4/3 * Math.tan((b-a)/4);
    return [
      [p0[0] - k * rx * Math.sin(a), p0[1] + k * ry * Math.cos(a)],
      [p1[0] + k * rx * Math.sin(b), p1[1] - k * ry * Math.cos(b)],
      p1
    ];
  };
  function interpolateContour(a, b, t, offset = [0,0]) {
    const point = (p,q) => {
      const mixed = mixPoint(p,q,t);
      return [mixed[0]+offset[0], mixed[1]+offset[1]];
    };
    let path = 'M' + format(point(a.start,b.start));
    a.segments.forEach((segment,index) => {
      path += 'C' + segment.map((p,j) => format(point(p,b.segments[index][j]))).join(' ');
    });
    return path + 'Z';
  }
  function polygon(points) { return 'M' + points.map(format).join('L') + 'Z'; }

  // Match torso landmarks rather than unrelated samples around the outline.
  // The feet have their own retraction and never shear into the round shoulder.
  const torsoVertices = [[62,176],[178,176],[178,74],[146,42],[72,42],[62,52],[62,176]];
  const torso = {start:torsoVertices[0],segments:torsoVertices.slice(1).map((point,i) => line(torsoVertices[i],point))};
  const dome = {start:[60,164],segments:[line([60,164],[180,164])]};
  for (let i=0; i<5; i++) dome.segments.push(curve(120,164,60,63,-i*Math.PI/5,-(i+1)*Math.PI/5));

  // This is one persistent orange path: the existing fold rounds into the sun.
  const foldCenter = [470/3,190/3];
  const corners = [[146,42],[146,74],[178,74]];
  const trianglePoints = [
    corners[0],mixPoint(corners[0],corners[1],.5),
    corners[1],mixPoint(corners[1],corners[2],.5),
    corners[2],mixPoint(corners[2],corners[0],.5),corners[0]
  ].map(point => [point[0]-foldCenter[0],point[1]-foldCenter[1]]);
  const triangle = {start:trianglePoints[0],segments:trianglePoints.slice(1).map((point,i) => line(trianglePoints[i],point))};
  const firstAngle = -2*Math.PI/3;
  const circle = {start:[12*Math.cos(firstAngle),12*Math.sin(firstAngle)],segments:[]};
  for (let i=0; i<6; i++) circle.segments.push(curve(0,0,12,12,firstAngle-i*Math.PI/3,firstAngle-(i+1)*Math.PI/3));

  // The same green rectangle pivots and widens into the logo's diagonal opening.
  const seamFrom = [[146,75.5],[175,75.5],[175,78.5],[146,78.5]];
  const seamTo = [[95.5,106.4],[99.8,104.6],[160.4,164],[133.9,164]];

    function render(value){
    const torsoT = stage(value,.20,.94);
    const retract = stage(value,.08,.40);
    const travel = stage(value,.15,.85);
    const rounding = stage(value,.22,.82);
    const seamT = stage(value,.23,.92);
    const plateT = stage(value,.46,.83);
    const tintT = stage(value,.53,.93);
    const closing = stage(value,.03,.21);

    const torsoPath = interpolateContour(torso,dome,torsoT);
    body.setAttribute('d',torsoPath); clip.setAttribute('d',torsoPath);
    const torsoBottom = mix(176,164,torsoT);
    [leftFoot,rightFoot].forEach(foot => {
      foot.setAttribute('y',torsoBottom.toFixed(4));
      foot.setAttribute('height',(26*(1-retract)).toFixed(4));
    });
    const pigment = [36,39,37].map((channel,i) => Math.round(mix(channel,[243,230,204][i],tintT)));
    body.style.fill = feet.style.fill = 'rgb(' + pigment.join(',') + ')';

    const foldPosition = [
      (1-travel)**2*foldCenter[0] + 2*(1-travel)*travel*162 + travel**2*120,
      (1-travel)**2*foldCenter[1] + 2*(1-travel)*travel*25 + travel**2*81
    ];
    sun.setAttribute('d',interpolateContour(triangle,circle,rounding,foldPosition));
    meridian.setAttribute('d',polygon(seamFrom.map((point,i) => mixPoint(point,seamTo[i],seamT))));

    const eyeScale = 1-.94*closing;
    eyes.setAttribute('transform','translate(0 ' + (112*(1-eyeScale)).toFixed(4) + ') scale(1 ' + eyeScale.toFixed(4) + ')');
    eyes.style.opacity = String(1-stage(value,.17,.29));
    const straightening = stage(value,0,.25);
    const nod = value < .25 ? 2*Math.sin(Math.PI*value/.25) : 0;
    character.setAttribute('transform','translate(0 ' + nod.toFixed(4) + ') rotate(' + mix(-5,0,straightening).toFixed(4) + ' 120 202)');
    plate.setAttribute('opacity',plateT.toFixed(4));
    const plateScale = mix(.92,1,plateT);
    plate.setAttribute('transform','translate(120 120) scale(' + plateScale.toFixed(4) + ') translate(-120 -120)');
    ground.style.opacity = String(.085*(1-stage(value,.62,.98)));


      svg.dataset.folded=String(value>.99);
    }
    let progress=0,frame=0,target=0;
    function setFolded(folded,immediate=false){
      if(!immediate&&target===(folded?1:0))return;
      target=folded?1:0;cancelAnimationFrame(frame);
      if(immediate||reduceMotion.matches){progress=target;render(progress);return;}
      const from=progress,start=performance.now(),duration=Math.max(200,Math.abs(target-from)*2400);
      const tick=now=>{const elapsed=clamp((now-start)/duration);progress=mix(from,target,elapsed);render(progress);if(elapsed<1)frame=requestAnimationFrame(tick);};
      frame=requestAnimationFrame(tick);
    }
    // Local acknowledgement starts with the first sighting, even on a slow link.
    function greet(){
      if(reduceMotion.matches)return;
      svg.animate?.([
        {translate:'0 0',rotate:'0deg'},
        {translate:'0 -5px',rotate:'-3deg',offset:.32},
        {translate:'0 1px',rotate:'1deg',offset:.72},
        {translate:'0 0',rotate:'0deg'}
      ],{duration:720,easing:'ease-in-out'});
    }
    const reduced=()=>setFolded(!!target,true);reduceMotion.addEventListener('change',reduced);
    render(0);
    function acknowledge(){
      if(reduceMotion.matches)return;
      svg.animate?.([{translate:'0 0'},{translate:'0 5px',offset:.4},{translate:'0 0'}],{duration:460,easing:'ease-in-out'});
    }
    return {setFolded,greet,acknowledge,destroy(){cancelAnimationFrame(frame);reduceMotion.removeEventListener('change',reduced);}};
  }
  root.MeridianCharacter={mount};
})(window);
