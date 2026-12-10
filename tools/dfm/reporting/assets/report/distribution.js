/* Rev9: transient numeric distribution views. Zoom preserves the measured page slot and report facts. */
(() => {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg', finite = Number.isFinite;
  const array = value => Array.isArray(value) ? value : [];
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const numbers = value => [...new Set(String(value || '').split(/\s+/).map(Number).filter(n => Number.isInteger(n) && n > 0))].sort((a,b) => a-b);
  const reduced = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  let serial = 0, zoomedOnce = false, pointer = null;
  const wheel = { last: -Infinity, owner: null };
  function niceUp(value, mantissas = [1, 2, 2.5, 5, 10]) {
    const power = 10 ** Math.floor(Math.log10(Math.max(value, Number.MIN_VALUE)));
    return (mantissas.find(n => n * power >= value * (1 - 1e-10)) || 10) * power;
  }
  function precision(axis) { return clamp(axis.display_decimals ?? (axis.unit === '°' ? 1 : axis.unit ? 3 : 2), 0, 10); }
  function rounded(value, decimals) { return Number(value.toFixed(decimals)); }
  function bins(points, step, thresholds, lo, hi) {
    const result = new Map(), cuts = [...thresholds].sort((a,b) => a-b);
    for (const point of points) {
      const v = point.value, k = Math.floor(v / step + .5 + 1e-9);
      const zone = cuts.filter(t => v > t).length, key = `${zone}:${k}`;
      if (!result.has(key)) result.set(key, { lo: Math.max(lo, (k-.5)*step, zone ? cuts[zone-1] : -Infinity),
        hi: Math.min(hi, (k+.5)*step, cuts[zone] ?? Infinity), points: [] });
      result.get(key).points.push(point);
    }
    return [...result.values()].sort((a,b) => a.lo-b.lo);
  }
  function packedDots(points, x, base, height, allowShift = false, chartWidth = 504) {
    const groups = new Map(), rows = Array.from({ length: Math.min(4, Math.max(1, Math.floor((base-10)/20)+1)) }, () => []);
    for (const p of points) { if (!groups.has(p.value)) groups.set(p.value, []); groups.get(p.value).push(p); }
    const marks = [];
    for (const [value, group] of [...groups].sort((a,b) => a[0]-b[0])) {
      for (const members of group.length > 4 ? [group] : group.map(p => [p])) {
        const label = members.length > 1 ? `×${members.length}` : String(members[0].issue_number ?? '').padStart(2,'0');
        const width = Math.max(19, label.length*7+8), anchorX=x(value);
        let cx=anchorX,left=cx-width/2,right=left+width;
        let row = rows.findIndex(spans => !spans.some(([l,r]) => left < r+2 && right > l-2));
        if(row<0&&allowShift){
          const choices=rows.flatMap((spans,index)=>[anchorX,...spans.flatMap(([l,r])=>[l-width/2-2,r+width/2+2])]
            .filter(c=>c-width/2>=12&&c+width/2<=chartWidth-12&&!spans.some(([l,r])=>c-width/2<r+2&&c+width/2>l-2))
            .map(c=>({row:index,c,delta:Math.abs(c-anchorX)}))).sort((a,b)=>a.delta-b.delta||a.row-b.row||a.c-b.c);
          if(choices.length){row=choices[0].row;cx=choices[0].c;left=cx-width/2;right=left+width;}
        }
        if (row < 0 || base-row*20-10 < 0 || base-row*20+10 > height) return null;
        rows[row].push([left,right]); marks.push({ x:cx, anchorX, y:base-row*20, width, label, points:members });
      }
    }
    return marks;
  }
  function mount(svg, model) {
    if (svg._distribution) return svg;
    const axis = model.axis, decimals = precision(axis), quantum = 10 ** -decimals;
    const points = array(model.points).filter(p => finite(p.value) && ['pass','fail'].includes(p.state)).map(p => ({ ...p, measuredValue:p.value, value:rounded(p.value,decimals) }));
    const fails = points.filter(p => p.state === 'fail'), passes = points.filter(p => p.state === 'pass');
    const thresholds = array(model.thresholds).map(t => typeof t === 'number' ? { value:t } : t).filter(t => finite(t.value));
    const legacy = svg.innerHTML, originalWidth = svg.viewBox.baseVal.width || 504;
    let height = Number(svg.dataset.dpHeight) || 42;
    const originalBounds = [axis.min, axis.max];
    let width = originalWidth, group = null, frame = 0, last = 0, mode = '', step = 0, fade = 0, settle = 0, noClick = 0;
    const state = { fullLo:axis.min, fullHi:axis.max, lo:axis.min, hi:axis.max, targetLo:axis.min, targetHi:axis.max };
    svg.dataset.distribution = 'true';
    function shape(tag, attrs, text, parent = svg) {
      const node = document.createElementNS(NS,tag);
      for (const [k,v] of Object.entries(attrs)) node.setAttribute(k,String(v));
      if (text !== undefined) node.textContent=String(text);
      parent.append(node); return node;
    }
    // Ratios retain their fixed precision; angles and dimensional values use
    // the same trimmed display as the problem card, never raw binary floats.
    const numberText = n => n!==0&&rounded(n,decimals)===0 ? n.toExponential(2)
      : axis.display_decimals !== undefined && !axis.unit ? rounded(n,decimals).toFixed(decimals) : String(rounded(n,decimals));
    const fmt = n => numberText(n)+(axis.unit ? '\u00a0'+axis.unit : '');
    const measured = p => p._displayText ?? ((p.text ?? numberText(p.measuredValue))+(axis.unit ? (['°','%'].includes(axis.unit)?'':'\u00a0')+axis.unit : ''));
    const thresholdText = t => t.label !== undefined && !/^[-+]?\d+(?:\.\d+)?$/.test(String(t.label))
      ? String(t.label) : numberText(t.value);
    const rangeText = (a,b) => {const labels=[a,b].map(thresholdText),suffix=axis.unit ? '\u00a0'+axis.unit : '';
      if(labels.some(n=>!/^[-+]?\d+(?:\.\d+)?$/.test(n)))return labels.join('–')+suffix;
      const digits=Math.max(...labels.map(n=>(n.split('.')[1]||'').length));
      return `${Number(labels[0]).toFixed(digits)}–${Number(labels[1]).toFixed(digits)}${suffix}`;};
    const zoomed = () => state.targetHi-state.targetLo < (state.fullHi-state.fullLo)*.999;
    function passAttributes(members) {
      const first = members[0];
      const low = members.reduce((v,p) => p.measuredValue<v.measuredValue?p:v,first);
      const high = members.reduce((v,p) => p.measuredValue>v.measuredValue?p:v,first);
      const lowText=measured(low),highText=measured(high);
      return { 'data-pass-count':members.length,
        'data-pass-tip':members.length === 1
          ? `${first.part_name||''}\u00a0${measured(first)}\u00a0通过`
          : `通过\u00a0${members.length}\u00a0处；显示值\u00a0${lowText === highText ? lowText : lowText+'–'+highText}` };
    }
    function issueAttributes(members) {
      const ns = numbers(members.map(p => p.issue_number).join(' '));
      const low=members.reduce((v,p)=>p.measuredValue<v.measuredValue?p:v,members[0]),high=members.reduce((v,p)=>p.measuredValue>v.measuredValue?p:v,members[0]);
      const lowText=measured(low),highText=measured(high);
      return { class:'dot f distribution-mark', 'data-p':ns.join(' '),
        'data-distribution-tip':`${members.length === 1 ? lowText : (lowText === highText ? '都是\u00a0'+lowText : lowText+'–'+highText)}；未通过\u00a0${members.length}\u00a0处`,
        tabindex:0, role:'link', 'aria-label':`未通过\u00a0${members.length}\u00a0处，跳到问题\u00a0${ns[0] ?? ''}` };
    }
    function draw(now = performance.now()) {
      const isZoomed = zoomed() || state.hi-state.lo < (state.fullHi-state.fullLo)*.999;
      svg.classList.toggle('distribution-zoomed',isZoomed);
      svg.dataset.distributionLo=String(state.lo); svg.dataset.distributionHi=String(state.hi);
      svg.setAttribute('viewBox',`0 0 ${width} ${height}`);
      // Keep approved <=12-point full-view geometry byte-for-byte except for the existing column scaling.
      if (!isZoomed && fails.length <= 12 && state.fullLo===originalBounds[0] && state.fullHi===originalBounds[1]) {
        svg.innerHTML=legacy;
        svg.querySelectorAll('.dot.f[data-p]').forEach(n => {
          const ids=numbers(n.dataset.p),members=fails.filter(p=>ids.includes(p.issue_number));
          if(members.length)for(const [k,v] of Object.entries(issueAttributes(members)))n.setAttribute(k,v);
        });
        svg.querySelectorAll('.dot.p').forEach((n,i)=>{const members=n.dataset.passIndexes!==undefined
          ? n.dataset.passIndexes.split(' ').map(k=>passes[Number(k)]).filter(Boolean) : [passes[i]].filter(Boolean);
          if(members.length)for(const[k,v]of Object.entries(passAttributes(members)))n.setAttribute(k,v);});
        const x = value => 12+(value-12)*(width-24)/(originalWidth-24);
        svg.querySelectorAll('rect,line,circle,text').forEach(n => {
          if(n.dataset.pillCx!==undefined){const w=Number(n.dataset.pillWidth);n.setAttribute('x',x(Number(n.dataset.pillCx))-w/2);return;}
          for(const key of ['x','x1','x2','cx','width']) if(n.hasAttribute(key)){const v=Number(n.getAttribute(key));if(finite(v))n.setAttribute(key,key==='width'?v*(width-24)/(originalWidth-24):x(v));}
        });
        svg.dataset.distributionMode='points'; controls(false); return false;
      }
      svg.replaceChildren();
      const lo=state.lo, hi=state.hi, span=hi-lo, x=v=>12+(v-lo)/span*(width-24);
      // Full-view rows are measured before pagination. Zoom may use bars when
      // its fixed slot cannot fit points; a small full view never does.
      if(!isZoomed&&fails.length<=12){
        while(height<87&&!packedDots(fails,x,height-17,height)){height+=20;}
        svg.dataset.dpHeight=String(height);svg.setAttribute('viewBox',`0 0 ${width} ${height}`);
        if(height!==42)svg.style.height=`calc(${height}*var(--u))`;
      }
      const base=height-17;
      const barsHeight=Math.max(3,Math.min(60,base-16)), top=base-barsHeight;
      const defs=shape('defs',{}), clipId=`distribution-${++serial}`, clip=shape('clipPath',{id:clipId},undefined,defs);
      shape('rect',{x:12,y:0,width:width-24,height},undefined,clip);
      for(const b of array(model.bands)) {
        const from=Math.max(lo,finite(b.from)?b.from:lo), to=Math.min(hi,finite(b.to)?b.to:hi);
        if(to<=from)continue;
        let fill='var(--chart-band-soft)';
        if(b.from===null||b.to===null||b.open_start||b.open_end){
          const id=clipId+'-fade-'+defs.childElementCount,g=shape('linearGradient',{id,x1:0,x2:1},undefined,defs);
          for(const [offset,opacity] of b.from===null||b.open_start?[[0,0],[.3,1],[1,1]]:[[0,1],[.7,1],[1,0]])shape('stop',{offset,'stop-color':'var(--chart-band-soft)','stop-opacity':opacity},undefined,g);
          fill=`url(#${id})`;
        }
        shape('rect',{x:x(from),y:top,width:x(to)-x(from),height:barsHeight,rx:3,fill});
      }
      shape('line',{x1:12,x2:width-12,y1:base,y2:base,stroke:'var(--chart-axis)','stroke-width':1.2});
      const visible=fails.filter(p=>p.value>=lo-1e-10&&p.value<=hi+1e-10), layout=visible.length<=12?packedDots(visible,x,base,height,!isZoomed,width):null;
      const nextMode=layout?'points':'bars', nextStep=Math.max(quantum,niceUp((state.targetHi-state.targetLo)/32));
      if(mode && (nextMode!==mode || nextMode==='bars'&&step!==nextStep))fade=now;
      mode=nextMode;step=nextStep;svg.dataset.distributionMode=mode;svg.dataset.distributionStep=String(step);
      const markLayer=shape('g',{class:'distribution-marks','clip-path':`url(#${clipId})`});
      const passed=new Map();
      for(const p of passes.filter(p=>p.value>=lo&&p.value<=hi)){
        const px=x(p.value),key=Math.round(px/8);
        if(!passed.has(key))passed.set(key,{x:px,members:[]});
        passed.get(key).members.push(p);
      }
      if(!visible.length)shape('text',{x:width/2,y:top+barsHeight/2+4,'text-anchor':'middle',class:'distribution-empty'},'这一段没有未通过的判定',markLayer);
      else if(layout)for(const point of layout){
        const g=shape('g',issueAttributes(point.points),undefined,markLayer);
        if(point.x!==point.anchorX)shape('line',{x1:point.anchorX,x2:point.x,y1:base,y2:point.y,stroke:'var(--chart-mark)','stroke-width':1,'data-distribution-anchor':point.anchorX},undefined,g);
        if(point.points.length>1||point.label.length>2)shape('rect',{x:point.x-point.width/2,y:point.y-9.5,width:point.width,height:19,rx:9.5,class:'distribution-point'},undefined,g);
        else shape('circle',{cx:point.x,cy:point.y,r:9.5,class:'distribution-point'},undefined,g);
        shape('text',{x:point.x,y:point.y+4,'text-anchor':'middle',class:'distribution-point-label'},point.label,g);
      } else {
        const segments=bins(visible,step,thresholds.map(t=>t.value),lo,hi), max=Math.max(1,...segments.map(b=>b.points.length)), labels=[];
        for(const bin of segments){
          const left=x(bin.lo)+.75,right=x(bin.hi)-.75,c=bin.points.length,h=Math.max(3,c/max*barsHeight),cx=(left+right)/2;
          const g=shape('g',issueAttributes(bin.points),undefined,markLayer);
          shape('rect',{x:left,y:base-h,width:Math.max(1.5,right-left),height:h,rx:1.2,class:'distribution-bar'},undefined,g);
          shape('rect',{x:Math.max(12,Math.min(left,cx-6)),y:top,width:Math.max(12,right-left),height:barsHeight+4,fill:'transparent'},undefined,g);
          Object.assign(bin,{cx,y:base-h,g});
        }
        for(const bin of segments.sort((a,b)=>b.points.length-a.points.length)){
          const count=bin.points.length;if(count<2||count<max/4)continue;
          const label=`×${count}`,w=label.length*7+4,cx=clamp(bin.cx,12+w/2,width-12-w/2),left=cx-w/2,right=cx+w/2;
          if(labels.some(([l,r])=>left<r+2&&right>l-2))continue;
          labels.push([left,right]);shape('text',{x:cx,y:bin.y-3,'text-anchor':'middle',class:'distribution-count'},label,bin.g);
        }
      }
      // Visible pass dots take precedence over neighbouring bars' transparent hit areas.
      for(const entry of passed.values()){
        shape('circle',{class:'dot p',cx:entry.x,cy:base,r:4.6,fill:'var(--chart-dot-pass)',stroke:'var(--page,#fff)','stroke-width':1.4,
          ...passAttributes(entry.members)},undefined,markLayer);
      }
      const shown=thresholds.filter(t=>t.value>=lo&&t.value<=hi), tickY=height;
      let leftReserve=0,rightReserve=0;
      if(isZoomed)for(const left of [true,false]){
        const count=fails.filter(p=>left?p.value<lo:p.value>hi).length,limits=thresholds.filter(t=>left?t.value<lo:t.value>hi);
        const parts=[...(count?[`另\u00a0${count}\u00a0处`]:[]),...limits.map(t=>'界限\u00a0'+fmt(t.value))];
        if(parts.length){const text=(left?'‹ ':'')+parts.join(' · ')+(left?'':' ›');shape('text',{x:left?12:width-12,y:tickY,'text-anchor':left?'start':'end',class:'distribution-edge'},text);if(left)leftReserve=text.length*7;else rightReserve=text.length*7;}
      }
      if(mode==='bars'||isZoomed){
        let ticks=[];
        for(const divisor of [4,6,8]){
          const interval=niceUp((state.targetHi-state.targetLo)/divisor,[1,2,5,10]),candidate=[];
          for(let n=Math.ceil(lo/interval);n*interval<=hi+1e-10;n++){
            const v=n*interval,px=x(v);if(shown.some(t=>Math.abs(x(t.value)-px)<44)||px<22+leftReserve||px>width-22-rightReserve)continue;candidate.push(v);
          }
          if(candidate.length>ticks.length)ticks=candidate;if(ticks.length>=3)break;
        }
        for(const v of ticks.slice(0,5)){shape('line',{x1:x(v),x2:x(v),y1:base,y2:base+4,stroke:'var(--rule)'});shape('text',{x:x(v),y:tickY,'text-anchor':'middle',class:'distribution-tick'},String(rounded(v,decimals)));}
      }
      const merge=shown.length===2&&Math.abs(x(shown[1].value)-x(shown[0].value))<44;
      shown.forEach((t,i)=>{shape('line',{x1:x(t.value),x2:x(t.value),y1:Math.max(1,top-3),y2:base+5,stroke:'var(--chart-limit)','stroke-width':1.2,'pointer-events':'none'});
        if(merge&&i)return;const label=merge?rangeText(shown[0],shown[1]):thresholdText(t)+(axis.unit&&!thresholdText(t).includes(axis.unit)?'\u00a0'+axis.unit:'');
        shape('text',{x:clamp(merge?(x(shown[0].value)+x(shown[1].value))/2:x(t.value),26,width-26),y:tickY,'text-anchor':'middle',class:'distribution-limit','pointer-events':'none'},label);
      });
      controls(isZoomed);
      const progress=fade&&!reduced()?Math.min(1,(now-fade)/200):1;markLayer.style.opacity=String(.25+.75*(1-(1-progress)**2));
      if(progress===1)fade=0;
      return progress<1;
    }
    function controls(isZoomed) {
      const control=shape('g',{class:`distribution-control${isZoomed?' on':zoomedOnce?'':' hint'}`,'data-report-transient':'distribution-control'});
      if(!isZoomed&&zoomedOnce)return;
      const label=isZoomed?`${fmt(state.lo)}–${fmt(state.hi)}　复原`:'滚轮可放大横轴',w=Math.min(width-24,label.length*7+48);
      shape('rect',{x:width-12-w,y:0,width:w,height:16,rx:8,fill:'var(--page,#fff)'},undefined,control);
      if(isZoomed){const tx=width-w-4;shape('line',{x1:tx,x2:tx+24,y1:8,y2:8,stroke:'var(--rule)'},undefined,control);shape('rect',{x:tx+(state.lo-state.fullLo)/(state.fullHi-state.fullLo)*24,y:5,width:Math.max(2,(state.hi-state.lo)/(state.fullHi-state.fullLo)*24),height:6,rx:2,fill:'var(--accent)'},undefined,control);}
      shape('text',{x:width-18,y:12,'text-anchor':'end',class:'distribution-control-text'},label,control);
      if(isZoomed){control.setAttribute('role','button');control.setAttribute('tabindex','0');control.setAttribute('aria-label','复原横轴');}
    }
    function settled() {
      clearTimeout(settle);settle=setTimeout(()=>{svg.classList.remove('distribution-busy');
        if(pointer&&svg.isConnected){const hit=document.elementFromPoint(...pointer)?.closest('.dot');if(hit&&svg.contains(hit))hit.dispatchEvent(new PointerEvent('pointerover',{bubbles:true}));}
      },120);
    }
    function tick(now){frame=0;if(!svg.isConnected)return;const alpha=1-Math.exp(-Math.max(1,now-(last||now-16))/55);last=now;
      state.lo+=(state.targetLo-state.lo)*alpha;state.hi+=(state.targetHi-state.hi)*alpha;
      const moving=Math.abs(state.lo-state.targetLo)+Math.abs(state.hi-state.targetHi)>(state.targetHi-state.targetLo)*.002;
      if(!moving){state.lo=state.targetLo;state.hi=state.targetHi;}
      const fading=draw(now);if(moving||fading)frame=requestAnimationFrame(tick);else{last=0;settled();}
    }
    function target(lo,span,sync=true){const full=state.fullHi-state.fullLo;
      const minFraction=group?Math.max(...group.map(c=>c.quantum*16/(c.state.fullHi-c.state.fullLo))):quantum*16/full;
      span=clamp(span,Math.min(full,full*minFraction),full);lo=clamp(lo,state.fullLo,state.fullHi-span);
      state.targetLo=lo;state.targetHi=lo+span;svg.classList.add('distribution-busy');clearTimeout(settle);
      document.querySelectorAll('.rv-dtip.on').forEach(n=>n.classList.remove('on'));
      if(zoomed()){zoomedOnce=true;document.documentElement.classList.add('distribution-has-zoomed');}
      if(reduced()){state.lo=lo;state.hi=lo+span;fade=0;draw();settled();}else if(!frame)frame=requestAnimationFrame(tick);
      if(sync&&group)for(const c of group)if(c!==controller){const s=c.state.fullHi-c.state.fullLo;c.target(c.state.fullLo+(lo-state.fullLo)/full*s,span/full*s,false);}
    }
    function resetNow(){cancelAnimationFrame(frame);clearTimeout(settle);frame=0;last=0;fade=0;state.lo=state.targetLo=state.fullLo;state.hi=state.targetHi=state.fullHi;svg.classList.remove('distribution-busy');draw();}
    const controller={svg,state,target,zoomed,resetNow,unit:axis.unit||'',quantum,resize(w){width=w;draw();},setGroup(g){group=g;},
      setBounds(lo,hi){state.fullLo=lo;state.fullHi=hi;resetNow();},
      wheel(event){const r=svg.getBoundingClientRect(),mul=event.deltaMode===1?16:event.deltaMode===2?400:1;let dx=event.deltaX*mul,dy=event.deltaY*mul;if(event.shiftKey&&!dx){dx=dy;dy=0;}
        const span=state.targetHi-state.targetLo;if(Math.abs(dx)>Math.abs(dy)){if(zoomed())target(state.targetLo+dx/Math.max(1,r.width)*span,span);return;}
        const p=clamp(((event.clientX-r.left)/r.width*width-12)/(width-24),0,1),anchor=state.lo+p*(state.hi-state.lo);
        const next=clamp(span*Math.exp(clamp(dy,-200,200)*(event.ctrlKey ? .012 : .0055)),Math.min(state.fullHi-state.fullLo,quantum*16),state.fullHi-state.fullLo);target(anchor-p*next,next);
      }};
    svg._distribution=controller;
    svg.addEventListener('pointerdown',e=>{if(e.button!==0||!zoomed()||e.target.closest('.distribution-control'))return;
      const start=e.clientX,lo=state.targetLo,span=state.targetHi-state.targetLo;let moved=false;
      const move=ev=>{if(!moved&&Math.abs(ev.clientX-start)<4)return;moved=true;svg.classList.add('distribution-dragging');target(lo-(ev.clientX-start)/svg.getBoundingClientRect().width*span,span);};
      const up=()=>{window.removeEventListener('pointermove',move);window.removeEventListener('pointerup',up);window.removeEventListener('pointercancel',up);svg.classList.remove('distribution-dragging');if(moved)noClick=performance.now()+100;};
      window.addEventListener('pointermove',move);window.addEventListener('pointerup',up);window.addEventListener('pointercancel',up);
    });
    svg.addEventListener('click',e=>{if(performance.now()<noClick){e.preventDefault();e.stopPropagation();return;}if(e.target.closest('.distribution-control.on')){e.preventDefault();e.stopPropagation();target(state.fullLo,state.fullHi-state.fullLo);}},true);
    svg.addEventListener('dblclick',e=>{if(!e.target.closest('.dot,.distribution-control'))target(state.fullLo,state.fullHi-state.fullLo);});
    svg.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.closest('.distribution-control.on')){e.preventDefault();target(state.fullLo,state.fullHi-state.fullLo);}else if(e.key==='Enter'&&e.target.closest('.dot.f'))e.target.closest('.dot.f').dispatchEvent(new MouseEvent('click',{bubbles:true}));});
    draw();return svg;
  }
  function link(root){const members=[...root.querySelectorAll('svg.dp')].map(s=>s._distribution).filter(Boolean);
    // Shared units share numeric coordinates; other units share the viewport fraction only.
    for(const unit of new Set(members.map(c=>c.unit))){const same=members.filter(c=>c.unit===unit),lo=Math.min(...same.map(c=>c.state.fullLo)),hi=Math.max(...same.map(c=>c.state.fullHi));
      if(same.length>1)for(const c of same)if(c.state.fullLo!==lo||c.state.fullHi!==hi)c.setBounds(lo,hi);
    }
    for(const c of members)c.setGroup(members);return root;
  }
  function resetAll(){document.querySelectorAll('svg[data-distribution]').forEach(svg=>svg._distribution?.resetNow());}
  window.addEventListener('pointermove',e=>{pointer=[e.clientX,e.clientY];},{passive:true});
  window.addEventListener('wheel',event=>{const now=performance.now();if(now-wheel.last>=300){const c=event.target.closest?.('svg[data-distribution]')?._distribution;
      const horizontal=Math.abs(event.deltaX)>Math.abs(event.deltaY)||event.shiftKey;wheel.owner=c&&(event.ctrlKey||c.zoomed()||!horizontal&&event.deltaY<0)?c:null;}
    wheel.last=now;if(wheel.owner?.svg.isConnected){event.preventDefault();wheel.owner.wheel(event);}
  },{capture:true,passive:false});
  window.addEventListener('beforeprint',resetAll);
  window.DFMReportDistribution={mount,link,resetAll,numbers};
})();
