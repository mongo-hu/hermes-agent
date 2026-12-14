/* The ring borrows measured page cards; it owns no engineering facts or saved state. */
(() => {
  'use strict';
  const WIDTH=1168,GAP=16,CELL=(WIDTH-2*GAP)/3,SCALE=.7,CX=640,CY=392;
  const clamp=(v,a,b)=>Math.max(a,Math.min(b,v)), mix=(a,b,t)=>a+(b-a)*t;
  const smooth=(a,b,v)=>{const t=clamp((v-a)/(b-a),0,1);return t*t*(3-2*t);};
  const pad=n=>String(n).padStart(2,'0');
  const node=(tag,cls,text)=>{const el=document.createElement(tag);if(cls)el.className=cls;if(text!==undefined)el.textContent=text;return el;};
  const button=(text,cls)=>{const el=node('button',cls,text);el.type='button';return el;};
  const angle=(w,r)=>2*Math.asin(Math.min(1,w/(2*r)));
  function solve(fn,target,lo){let hi=lo*64;while(fn(hi)>target)hi*=2;for(let n=0;n<80;n++){const mid=(lo+hi)/2;if(fn(mid)>target)lo=mid;else hi=mid;}return hi;}
  function curve(value){
    const match=value.match(/cubic-bezier\(([^)]*)\)/),p=match?.[1].split(',').map(Number);
    if(!p||p.length!==4||!p.every(Number.isFinite))throw new Error('卡片环动效参数无效');
    const[x1,y1,x2,y2]=p;
    return t=>{if(t<=0||t>=1)return clamp(t,0,1);let x=t;for(let n=0;n<8;n++){const d=3*x1*(1-x)**2+6*(x2-x1)*x*(1-x)+3*(1-x2)*x*x;if(Math.abs(d)<1e-7)break;x=clamp(x-(3*x1*x*(1-x)**2+3*x2*x*x*(1-x)+x**3-t)/d,0,1);}return 3*y1*x*(1-x)**2+3*y2*x*x*(1-x)+x**3;};
  }
  window.installReportCardRing=function(runtime){
    if(runtime.cardRing)return runtime.cardRing;
    const host=runtime.host||document.getElementById('reportPages');
    const css=getComputedStyle(document.documentElement),ms=name=>{const v=css.getPropertyValue(name).trim();return parseFloat(v)*(v.endsWith('ms')?1:1000)||0;};
    const times={view:ms('--duration-ring-view'),flip:ms('--duration-ring-flip'),step:ms('--duration-ring-step'),focus:ms('--duration-ring-focus'),min:ms('--duration-ring-snap-min'),max:ms('--duration-ring-snap-max'),idle:ms('--duration-ring-idle'),out:ms('--duration-ring-bump-out'),back:ms('--duration-ring-bump-back'),spread:ms('--duration-lg'),stagger:ms('--ring-stagger')};
    const ease={view:curve(css.getPropertyValue('--ease-ring-view')),flip:curve(css.getPropertyValue('--ease-ring-flip')),snap:curve(css.getPropertyValue('--ease-out-strong'))};
    const reduced=()=>matchMedia('(prefers-reduced-motion: reduce)').matches;
    let entries=[],unique=[],positions=[],widths=[],radius=1,length=1,closed=false,u=1;
    let overlay,stage,page,rig,scene,title,eyebrow,current,pageNumber,viewControls,recallButton,prev,next,thumb;
    let opener=null,scroll=null,bodyOverflow='',inertBefore=[],mode='closed',view='in',raf=0,frames=0;
    let tweens={},state={offset:0,bend:1,flip:0},geometry=[],mounted=new Map(),lastFront=-1;
    let drag=null,trackpad=null,snapTimer=0,transitionTimer=0,spreadEntries=[];
    const wrapDistance=v=>closed?((v+length/2)%length+length)%length-length/2:v;
    const wrapOffset=v=>closed?((v%length)+length)%length:v;
    const clampOffset=v=>closed?v:clamp(v,0,positions.at(-1)||0);
    function nearest(value){const x=wrapOffset(value);let at=0,d=Infinity;positions.forEach((p,i)=>{const delta=Math.abs(wrapDistance(p-x));if(delta<d){at=i;d=delta;}});return at;}
    const target=(value,i)=>closed?value+wrapDistance(positions[i]-wrapOffset(value)):positions[i];
    const front=()=>nearest(state.offset);
    function collect(){
      const doc=runtime.document||JSON.parse(document.getElementById('reportDocument').textContent),plans=runtime.pagePlan?.pages||[];
      const pages=[...host.querySelectorAll(':scope > .stage')];entries=[];
      plans.forEach((p,pi)=>{
        if(p.kind!=='issues')return;
        const sourcePage=pages[pi]?.querySelector('.rp');if(!sourcePage)return;
        const sourceCards=[...sourcePage.querySelectorAll('.issue-card')];
        for(const part of p.cards||[]){
          const source=sourceCards.find(c=>String(c.dataset.issue)===String(part.issue_number)&&Number(c.dataset.part)===Number(part.part||1));
          const issue=doc.issues?.find(i=>String(i.number)===String(part.issue_number));if(!source||!issue)continue;
          const pageBox=sourcePage.getBoundingClientRect(),box=source.getBoundingClientRect(),scale=pageBox.width/1280;
          entries.push({part:{...part,page_number:pi+1},issue,source,sourcePage,page:pi+1,width:CELL*part.span+GAP*(part.span-1),height:box.height/scale,x:(box.left-pageBox.left)/scale,y:(box.top-pageBox.top)/scale});
        }
      });
      entries.sort((a,b)=>Number(a.issue.number)-Number(b.issue.number)||Number(a.part.part||1)-Number(b.part.part||1));
      unique=[...new Set(entries.map(e=>e.issue.number))];
      widths=entries.map(e=>e.width*SCALE);positions=entries.length?[0]:[];
      for(let i=1;i<entries.length;i++)positions[i]=positions[i-1]+widths[i-1]/2+GAP+widths[i]/2;
      closed=entries.length>=14;if(!entries.length)return;
      length=positions.at(-1)+widths.at(-1)/2+GAP+widths[0]/2;
      const minimum=Math.max(...widths)/2+1,total=r=>widths.reduce((s,w)=>s+angle(w,r),0)+(closed?entries.length:entries.length-1)*angle(GAP,r);
      if(closed)radius=solve(total,2*Math.PI,minimum);
      else{radius=Math.max(minimum,solve(r=>14*(angle(CELL*SCALE,r)+angle(GAP,r)),2*Math.PI,CELL*SCALE/2+1));if(total(radius)>entries.length/14*2*Math.PI)radius=solve(total,entries.length/14*2*Math.PI,minimum);}
    }
    function refresh(){
      if(mode!=='closed')close({restoreFocus:false});collect();
      const toolbar=document.getElementById('cardRing');
      if(toolbar){toolbar.hidden=!entries.length;toolbar.disabled=!entries.length;toolbar.onclick=()=>open({issueNumber:runtime.selectedIssueNumber,opener:toolbar});}
      host.querySelectorAll('[data-deck-entry="page"],[data-card-ring-page]').forEach(entry=>{
        const containing=entry.closest('.stage'),index=[...host.children].indexOf(containing)+1;
        if(runtime.pagePlan?.pages?.[index-1]?.kind!=='issues')return;
        const exists=entries.some(e=>e.page===index);entry.hidden=!exists;entry.disabled=!exists;
        if(exists){entry.textContent='卡片环';entry.removeAttribute('aria-disabled');entry.removeAttribute('title');entry.setAttribute('aria-label','卡片环');if(entry.nextElementSibling?.textContent==='下一阶段提供')entry.nextElementSibling.remove();entry.onclick=()=>open({pageNumber:index,opener:entry});}
      });
    }
    function build(){
      overlay=node('div','report-ring-overlay');overlay.dataset.reportTransient='card-ring';overlay.setAttribute('role','dialog');overlay.setAttribute('aria-modal','true');overlay.setAttribute('aria-label','问题卡片环');
      stage=node('div','report-ring-stage');page=node('section','rp dkp report-ring-page');stage.append(page);overlay.append(stage);
      const header=node('div','rh'),identity=node('div');eyebrow=node('div','eb','问题详情 · 卡片环');title=node('div','ttl');identity.append(eyebrow,title);
      const controls=node('div','h ac ctl ring-controls');current=node('span','f12 i2 ring-current');current.setAttribute('aria-live','polite');viewControls=node('span','seg ring-view');
      for(const [value,label]of [['in','逐张'],['out','全览']]){const b=button(label);b.dataset.view=value;b.onclick=()=>setView(value);viewControls.append(b);}
      recallButton=button('卡片环','btn ring-recall');recallButton.onclick=()=>recall();recallButton.hidden=true;
      const exit=button('关闭','btn ring-close');exit.onclick=()=>close();controls.append(current,viewControls,recallButton,exit);header.append(identity,controls);
      scene=node('div','dkscene');scene.tabIndex=0;scene.setAttribute('aria-label','滚轮或方向键翻卡，回车排开，Esc 返回');rig=node('div','dkrig');rig.style.setProperty('--dkr','16');scene.append(rig);
      const bar=node('div','dkbar ctl');thumb=node('i');bar.append(thumb);scene.append(bar);
      const navigation=node('div','ring-navigation ctl');prev=button('上一张');next=button('下一张');prev.onclick=()=>step(-1);next.onclick=()=>step(1);navigation.append(prev,next,node('span','f11 i3','方向键翻卡 · 回车排开 · Esc 返回'));
      const footer=node('div','rf');pageNumber=node('span','ring-page-number num');footer.append(pageNumber);page.append(header,scene,navigation,footer);
      document.body.append(overlay);scene.addEventListener('wheel',wheel,{passive:false});scene.addEventListener('pointerdown',pointerDown);scene.addEventListener('pointermove',pointerMove);scene.addEventListener('pointerup',pointerUp);scene.addEventListener('pointercancel',pointerCancel);scene.addEventListener('lostpointercapture',pointerCancel);
      overlay.addEventListener('keydown',keydown);overlay.addEventListener('mouseover',event=>{const t=event.target.closest('.ring-current');if(t)t.title=t.scrollWidth>t.clientWidth?t.textContent:'';});
    }
    function measure(){if(!stage)return;const width=Math.max(960,Math.min(innerWidth,innerHeight*1280/720));stage.style.width=width+'px';u=width/1280;page.style.setProperty('--u',u+'px');rig.style.perspectiveOrigin=`${CX*u}px ${CY*u}px`;}
    function open(options={}){
      if(mode!=='closed')close({restoreFocus:false});collect();if(!entries.length)return false;
      opener=options.opener||document.activeElement;scroll={x:scrollX,y:scrollY};bodyOverflow=document.body.style.overflow;
      inertBefore=[...document.body.children].filter(e=>!['SCRIPT','STYLE'].includes(e.tagName)).map(e=>[e,e.inert]);for(const[e]of inertBefore)e.inert=true;
      document.body.style.overflow='hidden';build();measure();
      let index=options.pageNumber?entries.findIndex(e=>e.page===Number(options.pageNumber)):entries.findIndex(e=>String(e.issue.number)===String(options.issueNumber));if(index<0)index=0;
      state={offset:positions[index],bend:1,flip:0};view='in';mode='ring';lastFront=-1;tweens={};draw();rest();scene.focus({preventScroll:true});window.addEventListener('resize',resize);return true;
    }
    function stopMotion(){if(raf)cancelAnimationFrame(raf);raf=0;tweens={};clearTimeout(snapTimer);clearTimeout(transitionTimer);snapTimer=transitionTimer=0;trackpad=null;drag=null;}
    function close(options={}){
      if(mode==='closed')return;stopMotion();mode='closed';window.removeEventListener('resize',resize);overlay.remove();mounted.clear();overlay=stage=page=rig=scene=null;
      document.body.style.overflow=bodyOverflow;for(const[e,was]of inertBefore)if(e.isConnected)e.inert=was;inertBefore=[];
      if(scroll)window.scrollTo(scroll.x,scroll.y);if(options.restoreFocus!==false&&opener?.isConnected)opener.focus({preventScroll:true});
    }
    function resize(){if(mode==='closed')return;measure();if(mode==='spread')placeSpread(false);else{draw();rest();}}
    function make(index){
      const e=entries[index],wrap=node('div','dkc');wrap.dataset.ringIndex=index;wrap.style.width=`calc(${e.width}*var(--u))`;wrap.style.setProperty('--card-height',e.height);wrap.tabIndex=-1;wrap.setAttribute('aria-label',`问题 ${pad(e.issue.number)}${e.part.total>1?'，第 '+e.part.part+' 部分':''}`);
      const face=e.source.cloneNode(true);face.classList.add('dkf');face.style.gridColumn='auto';
      for(const n of [face,...face.querySelectorAll('[id],[contenteditable],a,button,input,textarea')]){n.removeAttribute('id');n.removeAttribute('contenteditable');if(n.matches('a,button,input,textarea'))n.tabIndex=-1;}
      const back=runtime.createCardBack(e.issue,e.part,entries.map(e=>e.part),e.page);
      wrap.append(face,back);wrap._front=face;wrap._back=back;rig.append(wrap);mounted.set(index,wrap);fitSummary(back,e);return wrap;
    }
    function summaryGroups(entry){
      const part=entry.part,rows=[...new Map([...(part.rows||[]),...(part.columns||[]).flat()].filter(r=>r.group>=0).map(r=>[r.group+':'+r.row,r])).values()];
      return (entry.issue.condition_groups||[]).flatMap((group,index)=>{
        const present=rows.filter(r=>r.group===index);if(!present.length)return [];
        const first=Math.min(...present.map(r=>r.row))+1,last=Math.max(...present.map(r=>r.row))+1;
        return [{label:(group.label||`第 ${index+1} 组`)+(group.logic_text?' · '+group.logic_text:''),whole:group.group_unmet_count??group.conditions.filter(r=>r.state==='fail').length,
          failed:present.filter(r=>r.state==='fail').length,range:`本部分第\u00a0${first}–${last}\u00a0条，共\u00a0${group.conditions.length}\u00a0条`}];
      });
    }
    function fitSummary(back,entry){
      const groups=summaryGroups(entry);
      if(entry.part.continued&&!back.classList.contains('wb')&&groups.length){
        const replacement=node('div','ring-summary-groups mt-a');
        for(const g of groups){const group=node('div','ring-summary-group');group.append(node('div','b7',g.label),node('div','',`整组未满足\u00a0${g.whole}\u00a0条；本部分未满足\u00a0${g.failed}\u00a0条`),node('div','i2',g.range));replacement.append(group);}
        back.querySelector('.dkst')?.replaceWith(replacement);
      }else if(entry.part.continued){
        [...back.querySelectorAll('.dkg')].forEach((box,i)=>{if(groups[i])box.insertBefore(node('div','gx',`本部分未满足\u00a0${groups[i].failed}\u00a0条`),box.querySelector('.gf'));});
      }
      const overflows=()=>[back,...back.querySelectorAll('.dkl,.dkr,.dkgs,.dkg,.dkst,.ring-summary-groups')].some(el=>el.scrollHeight>el.clientHeight+1||el.scrollWidth>el.clientWidth+1);
      if(!overflows())return;
      // Summary faces may collapse detailed explanation only after measuring an
      // actual overflow. The complete cloned front and all engineering rows stay.
      back.dataset.summarySimplified='true';
      const boxes=[...back.querySelectorAll('.dkg')];
      if(boxes.length){
        boxes.forEach((box,i)=>{
          box.querySelectorAll('.gi,.gx').forEach(n=>n.remove());
          const g=groups[i];if(g)box.insertBefore(node('div','gx',`本部分未满足\u00a0${g.failed}\u00a0条；完整条件见正面`),box.querySelector('.gf'));
        });
      }else if(groups.length){
        const replacement=node('div','ring-summary-groups mt-a');
        for(const g of groups){const group=node('div','ring-summary-group');group.append(node('div','b7',g.label),node('div','',`整组未满足\u00a0${g.whole}\u00a0条；本部分未满足\u00a0${g.failed}\u00a0条`),node('div','i2',g.range));replacement.append(group);}
        replacement.append(node('div','i2','完整条件见正面'));back.querySelector('.dkst')?.replaceWith(replacement);
      }else{
        const replacement=node('div','ring-summary-groups mt-a','完整实测、要求与说明见正面');back.querySelector('.dkst')?.replaceWith(replacement);
      }
    }
    function mount(indices){for(const[i,el]of mounted)if(!indices.has(i)){el.remove();mounted.delete(i);}for(const i of indices)if(!mounted.has(i))make(i);}
    function geometryAt(){
      const bend=state.bend,c=bend/radius,perspective=mix(Math.round(1.24*radius),Math.round(2.16*radius),(1-bend)/2),s=wrapOffset(state.offset),flat=Math.abs(c)<1e-6,angles=[],centers=[0];
      const gapAngle=flat?0:2*Math.asin(clamp(GAP*c/2,-1,1));
      if(!flat){for(const w of widths)angles.push(2*Math.asin(clamp(w*c/2,-1,1)));for(let i=1;i<entries.length;i++)centers[i]=centers[i-1]+angles[i-1]/2+gapAngle+angles[i]/2;}
      const circumference=flat?0:centers.at(-1)+angles.at(-1)/2+gapAngle+angles[0]/2;let theta=0;
      if(!flat){let k=-1;for(let i=0;i<positions.length-1;i++)if(s>=positions[i]&&s<positions[i+1]){k=i;break;}
        if(k>=0)theta=mix(centers[k],centers[k+1],(s-positions[k])/(positions[k+1]-positions[k]));
        else if(closed)theta=mix(centers.at(-1),circumference,(s-positions.at(-1))/(length-positions.at(-1)));
        else if(s<0)theta=entries.length>1?s*(centers[1]-centers[0])/(positions[1]-positions[0]):s*c;
        else theta=centers.at(-1)+(s-positions.at(-1))*(entries.length>1?(centers.at(-1)-centers.at(-2))/(positions.at(-1)-positions.at(-2)):c);
      }
      geometry=entries.map((e,i)=>{const distance=wrapDistance(positions[i]-s);let x=distance,z=0,a=0;
        if(!flat){a=centers[i]-theta;if(closed)a=((a+circumference/2)%circumference+circumference)%circumference-circumference/2;const chord=Math.cos(angles[i]/2);x=Math.sin(a)*chord/c;z=(1-Math.cos(a)*chord)/c;}
        const lag=Math.min(Math.abs(distance)/(6*(CELL*SCALE+GAP)),1),turn=Math.PI*smooth(0,1,state.flip*1.55-lag*.55),depth=Math.max(0,-z/(2*radius)),screen=x*perspective/Math.max(1,perspective-z),half=widths[i]/2*perspective/Math.max(1,perspective-z),hidden=z>perspective-140||Math.abs(screen)-half>680;
        return {x,z,rotation:(turn-a)*180/Math.PI,screen,depth,hidden,opacity:hidden?0:1-.5*smooth(.3,1,depth)*Math.max(0,-bend)};
      });return perspective;
    }
    function put(el,index,x,y,z,rotation,scale){el.style.transform=`translate3d(${((x-entries[index].width/2)*u).toFixed(3)}px,${((y-entries[index].height/2)*u).toFixed(3)}px,${(z*u).toFixed(3)}px) rotateY(${rotation.toFixed(3)}deg) scale(${scale})`;}
    function opacity(el,value){el._front.style.opacity=String(value);el._back.style.opacity=String(value);}
    function draw(){
      if(mode!=='ring')return;const perspective=geometryAt(),visible=new Set();rig.style.perspective=perspective*u+'px';
      geometry.forEach((g,i)=>{if(!g.hidden){visible.add(i);for(const delta of [-1,1]){const n=i+delta;if(closed)visible.add((n+entries.length)%entries.length);else if(n>=0&&n<entries.length)visible.add(n);}}});visible.add(front());mount(visible);
      const order=[...visible].sort((a,b)=>geometry[a].z-geometry[b].z);
      order.forEach((i,rank)=>{const el=mounted.get(i),g=geometry[i];put(el,i,CX+g.x,CY,g.z,g.rotation,SCALE);opacity(el,g.opacity);el.style.visibility=g.hidden?'hidden':'';el.style.zIndex=String(10+rank);});updateUI();
    }
    function updateUI(){
      const i=front(),e=entries[i];title.textContent='全部 '+unique.length+' 个问题';
      current.textContent=pad(unique.indexOf(e.issue.number)+1)+' / '+pad(unique.length)+'　'+e.issue.part_name+(e.part.total>1?' · '+e.part.part+'/'+e.part.total:'');
      pageNumber.textContent=pad(e.page)+' / '+pad(runtime.pagePlan.pages.length);
      for(const b of viewControls.children)b.classList.toggle('on',b.dataset.view===view);
      prev.disabled=next.disabled=entries.length<2;
      const fraction=clamp(wrapOffset(state.offset)/(closed?length:Math.max(positions.at(-1),1)),0,1),portion=Math.max(1/entries.length,.06);thumb.style.setProperty('--tw',portion*100+'%');thumb.style.transform=`translateX(${fraction*(1-portion)/portion*100}%)`;
      if(i!==lastFront){lastFront=i;runtime.selectedIssueNumber=e.issue.number;document.dispatchEvent(new CustomEvent('report-selection-change',{bubbles:true,detail:{issueNumber:e.issue.number,categoryNumber:e.issue.primary_category_number,source:'card-ring'}}));}
    }
    function blur(on){
      for(const[i,el]of mounted){const g=geometry[i];let value=0;
        if(on&&view==='out'&&state.bend<-.99&&g){const edge=widths[i]/2-CELL*SCALE/2;value=Math.max(14*Math.pow(smooth(110+edge,584+edge,Math.abs(g.screen)),1.4),14*Math.pow(smooth(.25,.8,g.depth),1.2));value=Math.round(value*2)/2;}
        const filter=value?`blur(${value*u}px)`:'';el.classList.toggle('soft',on);el._front.style.filter=filter;el._back.style.filter=filter;
      }
    }
    function rest(){if(mode==='ring')blur(true);}
    function loop(){raf=0;frames++;const now=performance.now();for(const key of Object.keys(tweens)){const t=tweens[key];if(!t)continue;const progress=clamp((now-t.start)/t.duration,0,1);state[key]=mix(t.from,t.to,t.ease(progress));if(progress===1){delete tweens[key];t.after?.();}}
      draw();if(Object.keys(tweens).length||drag)raf=requestAnimationFrame(loop);else rest();
    }
    function kick(){blur(false);if(!raf&&mode==='ring')raf=requestAnimationFrame(loop);}
    function tween(key,to,duration,fn= ease.snap,after){if(reduced())duration=key==='offset'?Math.min(duration,200):0;if(duration<=0){state[key]=to;delete tweens[key];draw();after?.();rest();return;}tweens[key]={from:state[key],to,duration,ease:fn,after,start:performance.now()};kick();}
    function snap(value,duration){const to=clampOffset(target(clampOffset(value),nearest(clampOffset(value))));tween('offset',to,duration??clamp(Math.abs(to-state.offset)*1.6,times.min,times.max));}
    const edge=CELL*SCALE/2;
    function rubber(value){if(closed||entries.length<2)return entries.length<2?0:value;const high=positions.at(-1),resist=x=>(1-1/(x*.55/edge+1))*edge;return value<0?-resist(-value):value>high?high+resist(value-high):value;}
    function step(delta){if(mode!=='ring'||entries.length<2)return;delta=delta>0?1:-1;const base=tweens.offset&&!tweens.offset.after?tweens.offset.to:target(state.offset,front()),i=nearest(base),n=i+delta;
      if(!closed&&(n<0||n>=entries.length)){if(reduced())return;const end=delta>0?positions.at(-1):0;tween('offset',end+delta*Math.min(edge,.18*(CELL*SCALE+GAP)),times.out,ease.snap,()=>tween('offset',end,times.back));return;}
      const j=(n+entries.length)%entries.length,d=delta*(widths[i]/2+GAP+widths[j]/2);tween('offset',closed?base+d:positions[j],times.step);
    }
    function setView(value){if(mode!=='ring'||!['in','out'].includes(value)||value===view)return;view=value;tween('bend',value==='in'?1:-1,times.view,ease.view);tween('flip',value==='in'?0:1,times.flip,ease.flip);}
    function placeSpread(animate){
      const chosen=entries[front()],all=entries.map((e,i)=>e.page===chosen.page?i:-1).filter(i=>i>=0);spreadEntries=all;
      for(const i of all)if(!mounted.has(i))make(i);
      for(const[i,el]of mounted){const rank=all.indexOf(i),e=entries[i];el.classList.toggle('anim',animate&&!reduced());el.style.setProperty('--dl',(rank<0||reduced()?0:rank*times.stagger)+'ms');
        if(rank>=0){put(el,i,e.x+e.width/2,e.y+e.height/2,0,0,1);opacity(el,1);el.style.visibility='';el.style.zIndex=String(500-rank);}
        else{const g=geometry[i];put(el,i,CX+g.x,CY+230,g.z-200,g.rotation,.5);opacity(el,0);}
      }
      eyebrow.textContent=chosen.sourcePage.querySelector('.eb')?.textContent||'问题详情';title.textContent=chosen.sourcePage.querySelector('.ttl')?.textContent||'问题详情';pageNumber.textContent=pad(chosen.page)+' / '+pad(runtime.pagePlan.pages.length);
      recallButton.hidden=false;viewControls.hidden=current.hidden=true;page.classList.add('spread');
    }
    function spread(){if(mode!=='ring'||drag)return;state.offset=target(state.offset,front());draw();tweens={};if(raf)cancelAnimationFrame(raf);raf=0;blur(false);mode='spread';placeSpread(true);recallButton.focus({preventScroll:true});}
    function recall(){if(mode!=='spread')return;mode='ring';page.classList.remove('spread');eyebrow.textContent='问题详情 · 卡片环';recallButton.hidden=true;viewControls.hidden=current.hidden=false;
      // A spread always shows fronts; recall returns to the selected browsing view.
      const order=spreadEntries.slice();for(const[i,el]of mounted){const rank=order.indexOf(i);el.classList.toggle('anim',!reduced());el.style.setProperty('--dl',(reduced()||rank<0?0:(order.length-1-rank)*times.stagger)+'ms');}
      draw();scene.focus({preventScroll:true});clearTimeout(transitionTimer);transitionTimer=setTimeout(()=>{for(const el of mounted.values())el.classList.remove('anim');rest();},reduced()?0:times.spread+Math.max(0,order.length-1)*times.stagger);
    }
    function wheel(event){if(mode!=='ring'||event.ctrlKey)return;const d=Math.abs(event.deltaX)>Math.abs(event.deltaY)?event.deltaX:event.deltaY;if(!d)return;event.preventDefault();if(entries.length<2)return;
      const notch=event.deltaMode===1||(Math.abs(d)>=50&&Number.isInteger(d)&&event.deltaX===0);
      if(notch){trackpad=null;clearTimeout(snapTimer);step(d>0?1:-1);}else{delete tweens.offset;if(trackpad===null)trackpad=state.offset;trackpad+=d/u;if(!closed)trackpad=clamp(trackpad,-3*CELL*SCALE,positions.at(-1)+3*CELL*SCALE);state.offset=reduced()?clampOffset(trackpad):rubber(trackpad);kick();clearTimeout(snapTimer);snapTimer=setTimeout(()=>{trackpad=null;snap(state.offset,times.min);},times.idle);}
    }
    function pointerDown(event){if(mode!=='ring'||event.button>0||event.ctrlKey||!event.isPrimary)return;delete tweens.offset;clearTimeout(snapTimer);trackpad=null;const card=event.target.closest('.dkc');
      drag={id:event.pointerId,x:event.clientX,origin:state.offset,lastX:event.clientX,lastTime:performance.now(),velocity:0,moved:false,card};if(card&&!reduced())card.classList.add('press');scene.setPointerCapture(event.pointerId);kick();
    }
    function pointerMove(event){if(!drag||event.pointerId!==drag.id)return;const dx=event.clientX-drag.x;if(Math.abs(dx)>4)drag.moved=true;const raw=drag.origin-dx/u;state.offset=reduced()?clampOffset(raw):rubber(raw);const now=performance.now(),dt=now-drag.lastTime;if(dt>4){drag.velocity=drag.velocity*.4-(event.clientX-drag.lastX)/u/dt*.6;drag.lastX=event.clientX;drag.lastTime=now;}}
    function pointerUp(event){if(!drag||event.pointerId!==drag.id)return;const ended=drag;drag=null;ended.card?.classList.remove('press');if(!ended.moved&&ended.card){const i=Number(ended.card.dataset.ringIndex);if(i===front()){snap(state.offset,200);spread();}else tween('offset',target(state.offset,i),times.focus);return;}const velocity=performance.now()-ended.lastTime>90?0:ended.velocity;snap(state.offset+velocity*260);}
    function pointerCancel(event){if(!drag||event.pointerId!==drag.id)return;drag.card?.classList.remove('press');drag=null;snap(state.offset,times.min);}
    function keydown(event){
      if(event.key==='Escape'){event.preventDefault();event.stopPropagation();if(mode==='spread')recall();else close();}
      else if(event.key==='Tab'){const focusables=[...overlay.querySelectorAll('button:not(:disabled),[tabindex="0"]')].filter(e=>!e.hidden&&e.getClientRects().length);const first=focusables[0],last=focusables.at(-1);if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}}
      else if(mode==='ring'&&['ArrowLeft','ArrowRight'].includes(event.key)){event.preventDefault();step(event.key==='ArrowRight'?1:-1);}
      else if(mode==='ring'&&event.key==='Enter'&&event.target===scene){event.preventDefault();spread();}
    }
    const api={refresh,open,close,spread,recall,setView,step,getState:()=>({mode,view,actualCards:entries.length,uniqueProblems:unique.length,closed,radius,positions:[...positions],widths:[...widths],front:entries.length?front():null,issueNumber:entries[front()]?.issue.number,part:entries[front()]?.part.part||1,page:entries[front()]?.page,offset:state.offset,edgeLimit:edge,unit:u,mounted:mounted.size,animating:Boolean(raf),frames,times:{...times},finite:geometry.every(g=>[g.x,g.z,g.rotation,g.opacity].every(Number.isFinite))})};
    runtime.cardRing=api;refresh();return api;
  };
})();
