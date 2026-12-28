/* Public document only: engineering decisions and identity never originate here. */
(() => {
  "use strict";
  const D = JSON.parse(document.getElementById("reportDocument").textContent),
    supplied = JSON.parse(document.getElementById("pagePlan").textContent);
  const host = document.getElementById("reportPages"),
    measure = document.getElementById("measure");
  const R = D.report,
    cats = D.categories || [],
    issues = D.issues || [],
    evidence = D.evidence || [];
  const S = {
    pass: "通过",
    fail: "未通过",
    indeterminate: "无法判定",
    not_applicable: "不适用",
    unsupported: "平台暂不支持",
    incomplete: "未完成",
    not_evaluated: "未执行",
  };
  const BODY = 548,
    WIDTH = 1168,
    GAP = 16,
    CELL = (WIDTH - 2 * GAP) / 3;
  const warnings = [];
  let plan,
    pages = [];
  const E = (tag, cls, text) => {
    const x = document.createElement(tag);
    if (cls) x.className = cls;
    if (text !== undefined && text !== null) {
      const value = String(text).replace(/(\d)[ \u00a0]*(?=(?:处|项|个|条|次|页|张)(?:[\s，。；：、）)]|$|其中|问题|检查))/gu,'$1\u00a0');
      // Keep each numeric value and its unit intact without rounding or
      // changing the public text. Layout may move the whole token to a row.
      const pattern =
        /[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?(?:[ \u00a0]*(?:degree|ratio|mm²|mm³|mm|cm|MPa|GPa|μm|um|m|°|%))?/g;
      let offset = 0;
      for (const match of value.matchAll(pattern)) {
        x.append(document.createTextNode(value.slice(offset, match.index)));
        const token = document.createElement("span");
        // Only .num and .vv override the default prose font style.
        token.className = "number-unit";
        token.textContent = match[0];
        x.append(token);
        offset = match.index + match[0].length;
      }
      x.append(document.createTextNode(value.slice(offset)));
    }
    return x;
  };
  const append = (p, ...xs) => {
    xs.filter(Boolean).forEach((x) => p.append(x));
    return p;
  };
  const num = (n) => String(n).padStart(2, "0");
  const issueByNumber = (n) =>
    issues.find((x) => String(x.number) === String(n));
  const labelState = (s) => S[s] || (s ? "未提供状态说明" : "");
  const arr = (v) => (Array.isArray(v) ? v : []);
  const val = (v) => (v === null || v === undefined ? "—" : String(v));
  function paragraph(text, cls = "body-text") {
    return E("p", cls, text || "");
  }
  function title(text, cls = "flow-title") {
    return E("div", cls, text);
  }
  function link(text, kind, index) {
    const a = E("a", "", text);
    a.href = "#";
    a.dataset.refKind = kind;
    a.dataset.refIndex = String(index);
    return a;
  }
  function image(index, caption, cls = "vis image-box", options = {}) {
    const box=E('div',cls), ev=evidence[index],uri=ev?.data_uri??D.image_assets?.[ev?.image_asset];
    if(uri){ const im=E('img','image');im.src=uri;im.dataset.evidence=String(index);im.alt=ev.caption||caption||'模型视图';box.append(im);
      if(arr(ev.markers).length){const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');svg.classList.add('marker-layer');svg.setAttribute('viewBox',`0 0 ${(ev.viewport||[1440,960]).join(' ')}`);svg.setAttribute('preserveAspectRatio','xMidYMid meet');
        const shape=(tag,attrs,text,parent=svg)=>{const n=document.createElementNS(ns,tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,v));if(text!==undefined)n.textContent=text;parent.append(n);return n;};
        for(const m of ev.markers){
          const g=shape('g',{class:'mkg','data-p':String(m.number)});
          if(m.group_id!==undefined)g.dataset.groupId=String(m.group_id);
          const end=m.leader_end||m.label;
          if(m.leader!==false){
            const ldr=shape('path',{class:'ldr',d:`M${m.anchor[0]} ${m.anchor[1]} L${end[0]} ${end[1]}`},undefined,g);
            if(m.group_center&&m.group_slot){
              ldr.dataset.anchorX=String(m.anchor[0]);ldr.dataset.anchorY=String(m.anchor[1]);
              ldr.dataset.groupCx=String(m.group_center[0]);ldr.dataset.groupCy=String(m.group_center[1]);
              ldr.dataset.groupDims=`${m.group_slot[2]},${m.group_slot[3]}`;
            }
            shape('circle',{class:'anc',cx:m.anchor[0],cy:m.anchor[1],r:m.reference_anchor_radius??4},undefined,g);
          }
          const circle=shape('circle',{class:'mk',cx:m.label[0],cy:m.label[1],r:m.reference_radius??24},undefined,g);
          const text=shape('text',{class:'mkt',x:m.label[0],y:m.label[1]+(m.reference_text_offset??12),'font-size':m.reference_font_size??40},num(m.number),g);
          if(!m.reference_font_size){
            text.dataset.sizeAtGrid='11.5';circle.dataset.radiusAtGrid='10';text.dataset.labelY=String(m.label[1]);
            if(m.group_center&&m.group_slot){
              circle.dataset.groupCx=String(m.group_center[0]);circle.dataset.groupCy=String(m.group_center[1]);
              circle.dataset.groupSlot=m.group_slot.join(',');
              text.dataset.groupCx=String(m.group_center[0]);text.dataset.groupCy=String(m.group_center[1]);
              text.dataset.groupSlot=m.group_slot.join(',');
            }
          }
        }
        box.append(svg);}
      if(ev.display_note==='穿透显示')box.append(E('span','image-display-note f11 i3','穿透显示'));
      if(ev.annotation_note&&!options.inlineLegendNote)box.append(E('span','image-annotation-note f11 i2',ev.annotation_note));
    }else box.append(E('div','image-placeholder',caption?.startsWith('未提供')?caption:'本次未提供可靠视图'));
    return box;
  }

  function locationBadge(issue) {
    const kind=issue.location?.kind, x=E('span','loc');
    append(x,E('span','sw '+(kind==='exact'?'x':kind==='range'?'p':'n')),document.createTextNode(kind==='exact'?'准确位置':kind==='range'?'所在范围':'未标出'));return x;
  }

  function editable(node,path,start=0,end=null,label='编辑文字') {
    node.dataset.editPath=JSON.stringify(path);node.dataset.editStart=String(start);
    node.dataset.editEnd=String(end??start+node.textContent.length);node.dataset.editLabel=label;
    return node;
  }
  function addEdit(path,label) {
    const b=E('button','edit-add screen-only',label);b.type='button';b.dataset.addEdit=JSON.stringify(path);return b;
  }
  const categoryNarratives=new Map();
  function interpretation(data, category = false, path=null, start=0) {
    const x=E('div','panel ai v g4'),h=E('div','h jb ac');h.append(E('span','b7 f13',category?'本类解读':'总体解读'));
    if(data?.text){const tag=E('span','tag',data.provenance||'AI 生成 · 未经工程确认');tag.style.background='#fff';h.append(tag);x.append(h);const p=paragraph(data.text,'f12');p.style.lineHeight='1.65';if(path&&['generated','succeeded'].includes(data.status))editable(p,path,start,start+data.text.length,category?'本类解读':'总体解读');x.append(p);}
    else append(x,h,paragraph(category?'本类未生成 AI 解读':data?.status==='failed'?'本报告不含 AI 解读（生成失败）':data?.status==='timeout'?'本报告不含 AI 解读（未在时限内生成）':'本报告不含 AI 解读（未启用）','f12 i2'));return x;
  }

  function pageIdentity() {
    const identity=append(E('span'),document.createTextNode(R.display_name+'　'),E('span','num',R.public_id));
    if(R.local_revision)append(identity,document.createTextNode('　本地修订\u00a0'),E('span','num',R.local_revision));
    return identity;
  }

  function page(kind,heading,eyebrow,content,meta={}) {
    const stage=E('section','stage'),rp=E('div','rp'+(kind==='category'?' catp'+(meta.wide?' wide':''):''));stage.dataset.pageKind=kind;stage.append(rp);
    if(kind==='cover')rp.append(content);else{
      const rh=E('div','rh'),eb=E('div','eb',eyebrow);eb.querySelectorAll('.number-unit').forEach(n=>n.classList.add('num'));rh.append(append(E('div'),eb,E('div','ttl',heading)));
      if(meta.category){const h=E('div','h g24 ab');for(const[v,label]of [[arr(meta.category.issue_numbers).length,'个未通过问题'],[meta.category.check_count,'项检查']]){const n=E('span','num b6',v);n.style.cssText='font-size:calc(30*var(--u));line-height:1';h.append(append(E('div','h ab g4'),n,E('span','f12 i2',label)));}rh.append(h);}
      if(kind==='overview'){const seg=E('span','seg');seg.id='ovView';seg.setAttribute('role','group');seg.setAttribute('aria-label','检查矩阵分组方式');for(const[v,label]of[['cat','按风险类别'],['st','按判定状态']]){const opt=E('span',v==='cat'?'on':'',label);opt.dataset.v=v;opt.setAttribute('role','button');opt.tabIndex=0;opt.setAttribute('aria-pressed',v==='cat'?'true':'false');seg.append(opt);}rh.append(append(E('div','h g8 ac ctl'),seg));}
      if(kind==='issues'){const b=E('button','btn ctl','卡片环');b.type='button';b.dataset.deckEntry='page';b.disabled=true;b.title='下一阶段提供';b.setAttribute('aria-label','卡片环，下一阶段提供');rh.append(append(E('span','h ac g8 ctl'),b,E('span','f11 i3','下一阶段提供')));}
      content.classList.add('bd','report-body');
      const identity=pageIdentity();
      append(rp,rh,content,append(E('div','rf'),identity,E('span','pgn','')));
    }return stage;
  }

  function measureElement(el, width) {
    const stage = E("div", "stage"),
      rp = E("div", "rp"),
      box = E("div", "measure-content");
    box.style.width = width + "px";
    append(stage, append(rp, append(box, el)));
    measure.append(stage);
    let h = 0;
    const before = document.documentElement.dataset.theme;
    for (const theme of ["light", "dark"]) {
      document.documentElement.dataset.theme = theme;
      syncCharts(el);
      h = Math.max(h, el.getBoundingClientRect().height, el.scrollHeight);
    }
    document.documentElement.dataset.theme = before;
    stage.remove();
    return h;
  }
  function finite(x) {
    return typeof x === "number" && Number.isFinite(x);
  }
  function normalizeQuantities(root) {
    const quantities=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
    while(quantities.nextNode()){
      const n=quantities.currentNode;
      if(n.parentElement?.closest('script,style'))continue;
      const text=n.data.replace(/(\d)[ \u00a0]*(?=处|项|个|条|次|页|张)/gu,'$1\u00a0');
      if(text!==n.data)n.data=text;
    }
  }
  function syncCharts(root) {
    normalizeQuantities(root);
    for(const head of root.querySelectorAll('.card-head')){
      const name=head.querySelector('.card-check-name');if(!name)continue;
      const style=getComputedStyle(name),line=parseFloat(style.lineHeight)||parseFloat(style.fontSize)*1.55,
        unit=(head.closest('.rp')?.getBoundingClientRect().width||1280)/1280;
      // Top-align the position tag only for wrapped headings.
      head.classList.toggle('wrapped',name.getBoundingClientRect().height>line+.5*unit);
    }
    // Use font metrics to move long requirements to a separate .rt row.
    for(const head of root.querySelectorAll('.ckh')){
      const pill=head.querySelector('.pill'),name=head.querySelector('.ckn'),count=head.querySelector('.cnt');
      if(!pill||!name||!count)continue;
      const reqRow=head.nextElementSibling?.classList.contains('ck-req-row')?head.nextElementSibling:null;
      head.classList.remove('requirement-next-line','count-next-line','req-below');
      pill.hidden=false;
      if(reqRow)reqRow.hidden=true;
      const unit=(head.closest('.rp')?.getBoundingClientRect().width||1280)/1280;
      const natural=n=>{const previous=n.style.cssText;n.style.cssText+=';width:max-content;min-width:max-content;max-width:none;flex:none;white-space:nowrap';const width=n.getBoundingClientRect().width;n.style.cssText=previous;return width;};
      const width=head.getBoundingClientRect().width,nw=natural(name),cw=natural(count),pw=natural(pill);
      if(nw+cw+pw+24*unit>width+.5){
        if(reqRow){pill.hidden=true;reqRow.hidden=false;head.classList.add('req-below');}
        else head.classList.add('requirement-next-line');
      }
      if(!head.classList.contains('req-below')&&nw+cw+12*unit>width+.5){
        head.classList.add('count-next-line');
      }else if(head.classList.contains('req-below')&&width-cw-12*unit<144*unit){
        head.classList.add('count-next-line');
      }
    }
    for(const svg of root.querySelectorAll('svg.marker-layer')){
      if(svg.closest('.dkc'))continue;
      const vb=svg.viewBox.baseVal,r=svg.getBoundingClientRect(),rp=svg.closest('.rp'),unit=(rp?.getBoundingClientRect().width||1280)/1280,scale=Math.min(r.width/vb.width,r.height/vb.height)/unit;
      if(scale>0){
        const pitch=22/scale, rad=10/scale;
        svg.querySelectorAll('[data-radius-at-grid]').forEach(n=>{
          n.setAttribute('r',String(Number(n.dataset.radiusAtGrid)/scale));
          if(n.dataset.groupSlot){
            const [col,row,rcols,rows]=n.dataset.groupSlot.split(',').map(Number);
            const cx=Number(n.dataset.groupCx)+(col-(rcols-1)/2)*pitch;
            const cy=Number(n.dataset.groupCy)+(row-(rows-1)/2)*pitch;
            n.setAttribute('cx',String(cx));n.setAttribute('cy',String(cy));
          }
        });
        svg.querySelectorAll('[data-size-at-grid]').forEach(n=>{
          n.setAttribute('font-size',String(Number(n.dataset.sizeAtGrid)/scale));
          if(n.dataset.groupSlot){
            const [col,row,rcols,rows]=n.dataset.groupSlot.split(',').map(Number);
            const cx=Number(n.dataset.groupCx)+(col-(rcols-1)/2)*pitch;
            const cy=Number(n.dataset.groupCy)+(row-(rows-1)/2)*pitch;
            n.setAttribute('x',String(cx));n.setAttribute('y',String(cy+3.8/scale));
          }else{
            n.setAttribute('y',String(Number(n.dataset.labelY)+3.8/scale));
          }
        });
        svg.querySelectorAll('path.ldr[data-group-dims]').forEach(p=>{
          const ax=Number(p.dataset.anchorX),ay=Number(p.dataset.anchorY),gx=Number(p.dataset.groupCx),gy=Number(p.dataset.groupCy);
          const [cols,rows]=p.dataset.groupDims.split(',').map(Number);
          const ehw=(cols-1)*pitch/2+rad+2/scale, ehh=(rows-1)*pitch/2+rad+2/scale;
          const dx=gx-ax,dy=gy-ay;
          let ex=gx,ey=gy;
          if(Math.abs(dx)>1e-6||Math.abs(dy)>1e-6){
            const tx=Math.abs(dx)>1e-6?ehw/Math.abs(dx):Infinity,ty=Math.abs(dy)>1e-6?ehh/Math.abs(dy):Infinity;
            const t=Math.min(tx,ty,1);
            ex=gx-dx*t;ey=gy-dy*t;
          }
          p.setAttribute('d',`M${ax} ${ay} L${ex} ${ey}`);
        });
      }
    }
    for(const svg of root.querySelectorAll('svg.dp')){
      const rp=svg.closest('.rp'),unit=(rp?.getBoundingClientRect().width||1280)/1280,w=svg.getBoundingClientRect().width/unit;
      if(!w)continue;
      if(svg._distribution){svg._distribution.resize(w);continue;}
      const vh=Number(svg.dataset.dpHeight)||42;
      const prev=svg.viewBox.baseVal.width||504;
      svg.setAttribute('viewBox',`0 0 ${w} ${vh}`);
      if(svg.dataset.categorical==='true')continue;
      const mapX=val=>12+(val-12)*(w-24)/(prev-24);
      svg.querySelectorAll('rect,line,circle,text').forEach(n=>{
        if(n.dataset.pillCx!==undefined){
          const cx=mapX(Number(n.dataset.pillCx)), pw=Number(n.dataset.pillWidth);
          n.dataset.pillCx=String(cx);
          n.setAttribute('x',String(cx-pw/2));
          n.setAttribute('width',String(pw));
          return;
        }
        for(const key of ['x','x1','x2','cx','width'])if(n.hasAttribute(key)){
          const value=Number(n.getAttribute(key));
          if(Number.isFinite(value))n.setAttribute(key,String(key==='width'?value*(w-24)/(prev-24):mapX(value)));
        }
      });
    }
    // Rev-7 §3.3: cap chips at two rows and link overflow to the issue cards.
    for(const refsBox of root.querySelectorAll('.ckb > .cps[data-total-issues]')){
      const total=Number(refsBox.dataset.totalIssues)||0;
      const chips=[...refsBox.querySelectorAll('a.cp')];
      chips.forEach(c=>{c.hidden=false;});
      const rowTops=[];
      let visible=0;
      for(const chip of chips){
        const top=Math.round(chip.offsetTop/4);
        if(!rowTops.includes(top))rowTops.push(top);
        if(rowTops.length>2){chip.hidden=true;}else{visible++;}
      }
      const hiddenCount=Math.max(0,total-visible);
      const cpg=refsBox.querySelector('.cpg');
      if(cpg){
        cpg.dataset.morePrefix=hiddenCount>0?`另\u00a0${hiddenCount}\u00a0个，`:'';
        if(cpg.dataset.cardPageIssues&&!cpg.dataset.pagesResolved){
          const pagesCount=cpg.dataset.cardPageIssues.split(',').length;
          const unitLabel=cpg.dataset.isIssueMap==='1'?'定位图':'问题卡';
          cpg.textContent=hiddenCount>0
            ?`另\u00a0${hiddenCount}\u00a0个，${unitLabel}第\u00a0000–000\u00a0页`
            :(pagesCount>1?`${unitLabel} 第 000 页`:`${unitLabel} 第 000 页`);
        }
      }
    }
    for (const row of root.querySelectorAll(".condition-row")) {
      if (
        [...row.querySelectorAll(".number-unit")].some(
          (token) =>
            token.getBoundingClientRect().width >
            token.parentElement.getBoundingClientRect().width + 0.5,
        )
      )
        row.classList.add("stacked-values");
    }
    for (const cell of root.querySelectorAll(".card-facts > div")) {
      if (
        [...cell.querySelectorAll(".number-unit")].some(
          (token) =>
            token.getBoundingClientRect().width >
            cell.getBoundingClientRect().width + 0.5,
        )
      )
        cell.classList.add("full-fact");
    }
    // Size the SVG to its column to preserve 11px labels at 1280px.
    for (const svg of root.querySelectorAll("svg.chart")) {
      const rp = svg.closest(".rp"),
        scale = rp ? rp.getBoundingClientRect().width / 1280 : 1,
        w = svg.getBoundingClientRect().width / scale;
      if (!w) continue;
      svg.setAttribute("viewBox", `0 0 ${w} 48`);
      for (const node of svg.children)
        for (const key of ["x", "x1", "x2", "cx", "width"])
          if (node.hasAttribute(key)) {
            node._chartBase ??= {};
            node._chartBase[key] ??= Number(node.getAttribute(key));
            node.setAttribute(key, String((node._chartBase[key] * w) / 504));
          }
    }
  }
  function fittingPrefix(text, fits) {
    const chars = Array.from(text),
      total = chars.length;
    let lo = 1,
      hi = total,
      best = 0;
    while (lo <= hi) {
      const mid = Math.floor((lo + hi) / 2);
      if (fits(chars.slice(0, mid).join(""))) {
        best = mid;
        lo = mid + 1;
      } else hi = mid - 1;
    }
    // Split within a paragraph only if it cannot fit on a page.
    if (best < total && best > 1) {
      const prefix = chars.slice(0, best).join(""),
        nl = prefix.lastIndexOf("\n");
      if (nl > prefix.length / 2)
        best = Array.from(prefix.slice(0, nl + 1)).length;
    }
    return [chars.slice(0, best).join(""), chars.slice(best).join("")];
  }
  function chart(model, distribution = false, variant = '') {
    if(!model)return E('div','f11 i2','没有可用数值');
    if(['gated','tiered'].includes(model.kind)&&!distribution)return append(E('div','jt'),tierStrip(model),chart(model.chart,false,variant));
    if(model.kind==='categorical'){const ns='http://www.w3.org/2000/svg',x=document.createElementNS(ns,'svg');x.classList.add('dp');x.dataset.categorical='true';x.setAttribute('viewBox','0 0 363 42');arr(model.points).forEach((p,i)=>{const d=document.createElementNS(ns,'circle');Object.entries({cx:16+i*14,cy:21,r:4.6,fill:'#a9b3bf',stroke:'#fff','stroke-width':1.4}).forEach(([k,v])=>d.setAttribute(k,v));x.append(d);});return x;}
    if(model.kind!=='range'){
      const rows=E('div','chart-rows');if(model.label||model.text)rows.append(E('div','f12 i2',model.label||model.text));
      for(const row of arr(model.rows||model.tiers||model.conditions)){
        const r=E('div','v g4');if(row.label||row.text)r.append(E('div','f12 i2',row.label||row.text));
        if(row.chart)r.append(chart(row.chart,distribution));else if(row.state||row.measured_text||row.requirement_text)r.append(E('div','f12',`${row.measured_text||''}　${row.requirement_text||''}　${labelState(row.state)}`));rows.append(r);
      }if(distribution)window.DFMReportDistribution?.link(rows);return rows;
    }
    const a=model.axis||{},points=arr(model.points).filter(p=>finite(p.value)&&!['indeterminate','not_applicable'].includes(p.state));
    if(!finite(a.min)||!finite(a.max)||a.max<=a.min)return E('div','f11 i2',model.text||'没有可用数值');
    const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');svg.classList.add(distribution?'dp':'range-strip');svg.setAttribute('preserveAspectRatio','xMinYMid meet');svg.style.cssText='width:100%;display:block';svg.setAttribute('role','img');svg.setAttribute('aria-label',model.label||'实测相对要求的分布');
    const shape=(tag,attrs,text,parent=svg)=>{const n=document.createElementNS(ns,tag);for(const[k,v]of Object.entries(attrs))n.setAttribute(k,String(v));if(text!==undefined)n.textContent=String(text);parent.append(n);return n;};
    const at=n=>(distribution?12:0)+(n-a.min)/(a.max-a.min)*(distribution?480:200),fmt=(n,unit='')=>{const precision=a.display_decimals??(unit==='°'?1:unit?3:2),x=Number(n.toFixed(precision)),text=n!==0&&x===0?n.toExponential(2):a.display_decimals!==undefined?(Object.is(x,-0)?0:x).toFixed(precision):String(Object.is(x,-0)?0:x);return text+(unit?' '+unit:'');};
    if(!distribution){
      svg.setAttribute('viewBox','0 0 200 30');
      if(model.operator==='between'&&finite(model.bands?.[0]?.from)&&finite(model.bands?.[0]?.to)){svg.dataset.rangeLower=model.bands[0].from;svg.dataset.rangeUpper=model.bands[0].to;}
      shape('rect',{x:0,y:14,width:200,height:4,rx:2,fill:'#e6eaef'});
      arr(model.bands).forEach((b)=>{const from=finite(b.from)?b.from:a.min,to=finite(b.to)?b.to:a.max;let fill='#c5d4e8';if(b.from===null||b.to===null||b.open_start||b.open_end){const defs=shape('defs',{}),id='range-'+Math.random().toString(36).slice(2),gradient=shape('linearGradient',{id,x1:0,x2:1},undefined,defs);for(const[offset,opacity]of (b.from===null||b.open_start?[[0,0],[.3,1],[1,1]]:[[0,1],[.7,1],[1,0]]))shape('stop',{offset,'stop-color':fill,'stop-opacity':opacity},undefined,gradient);fill=`url(#${id})`;}
        shape('rect',{x:at(Math.max(a.min,from)),y:12,width:Math.max(0,at(Math.min(a.max,to))-at(Math.max(a.min,from))),height:8,rx:2,fill});});
      const thresholds=arr(model.thresholds).map(t=>typeof t==='number'?{value:t}:t).filter(t=>finite(t.value));
      const tickLabels=thresholds.map(t=>String(t.label??fmt(t.value)));
      const tickMeasure=document.createElement('canvas').getContext('2d');
      if(tickMeasure)tickMeasure.font='6.5px Barlow';
      const crowdedRange=model.operator==='between'&&thresholds.length===2&&tickMeasure&&
        Math.abs(at(thresholds[1].value)-at(thresholds[0].value))<
          (tickMeasure.measureText(tickLabels[0]).width+tickMeasure.measureText(tickLabels[1]).width)/2+3;
      if(crowdedRange){
        // Combine only colliding interval endpoints; other ticks stay in place.
        const decimals=Math.max(a.display_decimals??0,...tickLabels.map(t=>(t.match(/\.(\d+)/)?.[1]||'').length));
        const label=thresholds.map(t=>t.value.toFixed(decimals)).join('–');
        const tick=shape('text',{x:(at(thresholds[0].value)+at(thresholds[1].value))/2,y:9,'font-size':6.5,fill:'#55606c','text-anchor':'middle','font-family':'Barlow'},label);
        tick.dataset.combinedRange='true';
      }else thresholds.forEach((t,i)=>{shape('text',{x:at(t.value),y:29,'font-size':6.5,fill:'#55606c','text-anchor':'middle','font-family':'Barlow'},tickLabels[i]);});
      for(const p of points){const x=at(p.value);shape('line',{x1:x,y1:9,x2:x,y2:23,stroke:'#17202a','stroke-width':1.6});shape('text',{x,y:6.5,'font-size':7,'font-weight':600,fill:'#17202a','text-anchor':'middle','font-family':'Barlow'},p.text||fmt(p.value,a.unit));}
      if(variant==='gallery'){
        svg.setAttribute('viewBox','0 0 349 52');
        for(const n of svg.querySelectorAll('rect,line,text')){
          for(const k of ['x','x1','x2'])if(n.hasAttribute(k))n.setAttribute(k,String(6+Number(n.getAttribute(k))*337/200));
          if(n.hasAttribute('width'))n.setAttribute('width',String(Number(n.getAttribute('width'))*337/200));
          if(n.tagName==='rect'){const base=Number(n.getAttribute('y'))===14;Object.entries({y:base?24.4:21,height:base?7:14,rx:3.5}).forEach(([k,v])=>n.setAttribute(k,v));}
          else if(n.tagName==='line'){n.setAttribute('y1',15.7);n.setAttribute('y2',40);n.setAttribute('stroke-width',2.8);}
          else{const threshold=Number(n.getAttribute('y'))===29,combined=n.dataset.combinedRange==='true';n.setAttribute('y',combined?15.7:threshold?50.5:11.3);n.setAttribute('font-size',threshold||combined?11.3:12.2);}
        }
      }
      return svg;
    }
    // Keep the full-view slot during zoom to avoid repagination.
    const failPoints=points.filter(p=>p.state==='fail'), passPoints=points.filter(p=>p.state!=='fail');
    const failures=failPoints.length;
    const highDensity=failures>12, densePasses=highDensity||points.length>20;
    const distributionDigits=a.display_decimals??(a.unit==='°'?1:a.unit?3:2);
    const distributionNumber=n=>n!==0&&Number(n.toFixed(distributionDigits))===0?n.toExponential(2):a.display_decimals!==undefined&&!a.unit
      ? Number(n.toFixed(distributionDigits)).toFixed(distributionDigits) : String(Number(n.toFixed(distributionDigits)));
    const distributionThreshold=t=>t.label!==undefined&&!/^[-+]?\d+(?:\.\d+)?$/.test(String(t.label))?String(t.label):distributionNumber(t.value);
    const distributionRange=(left,right)=>{const labels=[left,right].map(distributionThreshold);if(labels.some(n=>!/^[-+]?\d+(?:\.\d+)?$/.test(n)))return labels.join('–');const digits=Math.max(...labels.map(n=>(n.split('.')[1]||'').length));return `${Number(labels[0]).toFixed(digits)}–${Number(labels[1]).toFixed(digits)}`;};
    const plotted=[];

    // Bin dense pass points per pixel.
    if(densePasses&&passPoints.length>8){
      const passBins=new Map();
      for(const [index,p] of passPoints.entries()){
        const x=at(p.value), bk=Math.round(x/9);
        if(!passBins.has(bk))passBins.set(bk,{sumX:0,count:0,p,indexes:[]});
        const b=passBins.get(bk);b.sumX+=x;b.count+=1;b.indexes.push(index);
      }
      for(const b of passBins.values()){
        const bx=b.sumX/b.count;
        plotted.push({kind:'pass',x:bx,r:4.4,hw:4.4,hh:4.4,p:b.p,indexes:b.indexes});
      }
    }else{
      for(const p of passPoints){
        plotted.push({kind:'pass',x:at(p.value),r:4.6,hw:4.6,hh:4.6,p});
      }
    }

    const thresholds=arr(model.thresholds).map(t=>typeof t==='number'?{value:t}:t).filter(t=>finite(t.value));
    const thresholdVals=thresholds.map(t=>t.value).sort((u,v)=>u-v);
    const zoneOf=v=>{let z=0;for(const tv of thresholdVals)if(v>tv)z++;return z;};

    // Merge failures only within the same zone.
    if(highDensity){
      const sortedFails=failPoints.map(p=>({p,x:at(p.value),zone:zoneOf(p.value)})).sort((u,v)=>u.zone-v.zone||u.x-v.x);
      const bins=[];
      for(const entry of sortedFails){
        const last=bins[bins.length-1];
        if(last&&last.zone===entry.zone&&Math.abs(entry.x-last.anchorX)<=24){
          last.entries.push(entry);
          last.sumX+=entry.x;
        }else{
          bins.push({zone:entry.zone,anchorX:entry.x,sumX:entry.x,entries:[entry]});
        }
      }
      for(const b of bins){
        const bx=Math.max(22,Math.min(482,b.sumX/b.entries.length));
        if(b.entries.length>1){
          const lbl=`×${b.entries.length}`;
          const pw=Math.max(28,lbl.length*7.4+10);
          plotted.push({
            kind:'fail-merged',x:bx,count:b.entries.length,r:9.5,pw,hw:pw/2,hh:9.5,
            issueNumbers:b.entries.map(e=>e.p.issue_number).filter(v=>v!==undefined),
          });
        }else{
          plotted.push({kind:'fail',x:bx,r:4.6,hw:4.6,hh:4.6,numbered:false,p:b.entries[0].p});
        }
      }
    }else{
      const failGroups=new Map();
      for(const p of failPoints){
        const x=at(p.value), vkey=String(Number(p.value.toFixed(6)));
        if(!failGroups.has(vkey))failGroups.set(vkey,{value:p.value,x,points:[]});
        failGroups.get(vkey).points.push(p);
      }
      for(const grp of failGroups.values()){
        if(grp.points.length>4){
          const lbl=`×${grp.points.length}`;
          const pw=Math.max(26,lbl.length*7.4+10);
          plotted.push({
            kind:'fail-merged',x:grp.x,count:grp.points.length,r:9.5,pw,hw:pw/2,hh:9.5,
            issueNumbers:grp.points.map(p=>p.issue_number).filter(v=>v!==undefined),
          });
        }else{
          for(const p of grp.points){
            const numbered=p.issue_number!==undefined&&failures<=12;
            const r=numbered?9.5:4.6,pw=numbered&&num(p.issue_number).length>2?Math.max(19,num(p.issue_number).length*7+8):null;
            plotted.push({kind:'fail',x:grp.x,r,hw:pw?pw/2:r,hh:r,pw,numbered,p});
          }
        }
      }
    }

    // Pack failures on the central row first. Keep pass dots clear of labels.
    const packOrder=[...plotted].sort((u,v)=>{
      const pu=u.kind==='pass'?1:0, pv=v.kind==='pass'?1:0;
      if(pu!==pv)return pu-pv;
      if(v.hw!==u.hw)return v.hw-u.hw;
      return u.x-v.x;
    });
    const rows=[]; // each row: array of {l, r, maxHh}
    for(const item of packOrder){
      const pad=item.r>6?3:2;
      const l=item.x-item.hw-pad, r=item.x+item.hw+pad;
      let chosen=-1;
      for(let ri=0;ri<rows.length;ri++){
        if(!rows[ri].some(seg=>l<seg.r&&r>seg.l)){chosen=ri;break;}
      }
      if(chosen<0&&item.kind!=='pass'&&!highDensity&&rows.length>=4){
        const choices=rows.slice(0,4).flatMap((spans,index)=>[item.x,...spans.flatMap(seg=>[seg.l-item.hw-pad,seg.r+item.hw+pad])]
          .filter(x=>x-item.hw>=12&&x+item.hw<=492&&!spans.some(seg=>x-item.hw-pad<seg.r&&x+item.hw+pad>seg.l))
          .map(x=>({index,x,distance:Math.abs(x-item.x)}))).sort((u,v)=>u.distance-v.distance||u.index-v.index||u.x-v.x);
        if(choices.length){item.anchorX=item.x;item.x=choices[0].x;chosen=choices[0].index;}
      }
      if(chosen<0){chosen=rows.length;rows.push([]);}
      rows[chosen].push({l:item.x-item.hw-pad,r:item.x+item.hw+pad,hh:item.hh});
      item.row=chosen;
    }
    const rowCount=Math.max(1,rows.length);
    const rowHeights=rows.map(r=>Math.max(...r.map(seg=>seg.hh)));
    // Compute exact non-overlapping y center for each row.
    let viewH=42, axisY=21, bandY=11, bandH=20, limitY1=8, limitY2=33, tickY=42;
    const rowY=[axisY];
    if(rowCount>1){
      const gap=4;
      let cursor=4;
      rowY.length=0;
      for(let ri=0;ri<rowCount;ri++){
        const cy=cursor+rowHeights[ri];
        rowY.push(cy);
        cursor=cy+rowHeights[ri]+gap;
      }
      axisY=rowY[0];
      bandY=Math.max(2,axisY-10);
      bandH=20;
      limitY1=2;
      limitY2=cursor-gap+3;
      tickY=limitY2+13;
      viewH=Math.ceil(tickY+3);
    }
    svg.setAttribute('viewBox',`0 0 504 ${viewH}`);
    svg.dataset.dpHeight=String(viewH);
    if(viewH!==42)svg.style.height=`calc(${viewH}*var(--u))`;
    arr(model.bands).forEach((b)=>{const from=finite(b.from)?b.from:a.min,to=finite(b.to)?b.to:a.max;let fill='#e3ebf5';if(b.from===null||b.to===null||b.open_start||b.open_end){const defs=shape('defs',{}),id='range-'+Math.random().toString(36).slice(2),gradient=shape('linearGradient',{id,x1:0,x2:1},undefined,defs);for(const[offset,opacity]of (b.from===null||b.open_start?[[0,0],[.3,1],[1,1]]:[[0,1],[.7,1],[1,0]]))shape('stop',{offset,'stop-color':fill,'stop-opacity':opacity},undefined,gradient);fill=`url(#${id})`;}
      shape('rect',{x:at(Math.max(a.min,from)),y:bandY,width:Math.max(0,at(Math.min(a.max,to))-at(Math.max(a.min,from))),height:bandH,rx:3,fill});});
    shape('line',{x1:12,y1:axisY,x2:492,y2:axisY,stroke:'#d3d9e0','stroke-width':1.2});
    const mergeThresholdLabels=thresholds.length===2&&Math.abs(at(thresholds[1].value)-at(thresholds[0].value))<34;
    thresholds.forEach((t,i)=>{
      shape('line',{x1:at(t.value),y1:limitY1,x2:at(t.value),y2:limitY2,stroke:'#8fa6c6','stroke-width':1.2});
      if(mergeThresholdLabels){
        if(i===0){
          const mid=(at(thresholds[0].value)+at(thresholds[1].value))/2;
          let lbl=distributionRange(thresholds[0],thresholds[1]);
          if(a.unit&&!String(lbl).includes(a.unit))lbl+='\u00a0'+a.unit;
          shape('text',{x:mid,y:tickY,'font-size':11,fill:'#55606c','text-anchor':'middle','font-family':'Barlow'},lbl);
        }
        return;
      }
      let label=distributionThreshold(t);
      if(a.unit&&!String(label).includes(a.unit))label+='\u00a0'+a.unit;
      shape('text',{x:at(t.value),y:tickY,'font-size':11,fill:'#55606c','text-anchor':'middle','font-family':'Barlow'},label);
    });
    // Draw failures above pass dots.
    const drawOrder=[...plotted].sort((u,v)=>(u.kind==='pass'?0:1)-(v.kind==='pass'?0:1));
    for(const item of drawOrder){
      const y=rowY[item.row??0]??axisY;
      if(item.kind==='pass'){
        shape('circle',{class:'dot p',cx:item.x,cy:y,r:item.r,fill:'#a9b3bf',stroke:'#fff','stroke-width':1.4,...(item.indexes?{'data-pass-indexes':item.indexes.join(' ')}:{})});
      }else if(item.kind==='fail-merged'){
        const label=`×${item.count}`;
        const pw=item.pw||Math.max(26,label.length*7.4+10);
        const group=shape('g',{class:'dot f','data-p':item.issueNumbers.join(' ')});
        const pill=shape('rect',{x:item.x-pw/2,y:y-9.5,width:pw,height:19,rx:9.5,fill:'#17202a',stroke:'#fff','stroke-width':1.6},undefined,group);
        pill.dataset.pillCx=String(item.x);pill.dataset.pillWidth=String(pw);
        shape('text',{x:item.x,y:y+4,'font-size':11,'font-weight':600,fill:'#fff','text-anchor':'middle','font-family':'Barlow'},label,group);
      }else{
        const group=shape('g',{class:'dot f','data-p':item.p.issue_number??''});
        if(item.anchorX!==undefined)shape('line',{x1:item.anchorX,x2:item.x,y1:axisY,y2:y,stroke:'#17202a','stroke-width':1,'data-distribution-anchor':item.anchorX},undefined,group);
        if(item.pw){const pill=shape('rect',{x:item.x-item.pw/2,y:y-item.r,width:item.pw,height:item.r*2,rx:item.r,fill:'#17202a',stroke:'#fff','stroke-width':1.6},undefined,group);pill.dataset.pillCx=String(item.x);pill.dataset.pillWidth=String(item.pw);}
        else shape('circle',{cx:item.x,cy:y,r:item.r,fill:'#17202a',stroke:'#fff','stroke-width':1.6},undefined,group);
        if(item.numbered)shape('text',{x:item.x,y:y+4,'font-size':11,'font-weight':600,fill:'#fff','text-anchor':'middle','font-family':'Barlow'},num(item.p.issue_number),group);
      }
    }
    // Reuse display text only. Leave report data and numeric judgments intact.
    const displayedModel={...model,points:arr(model.points).map(p=>{
      const texts=arr(issueByNumber(p.issue_number)?.measured).filter(m=>m.value===p.value&&m.unit===(a.unit||'')).map(m=>m.text);
      return texts.length&&texts.every(text=>text===texts[0])?{...p,_displayText:texts[0]}:p;
    })};
    return window.DFMReportDistribution?.mount(svg,displayedModel)||svg;
  }

  function countLabel(c={}) {const x=E('span','cnt');append(x,document.createTextNode('判定 '),E('b','',c.total??['fail','pass','indeterminate','not_applicable'].reduce((n,k)=>n+(c[k]||0),0)),document.createTextNode('\u00a0处'));for(const k of ['fail','pass','indeterminate','not_applicable'])if(c[k])append(x,document.createTextNode('　'+S[k]+' '),E('b','',c[k]));return x;}
  function countText(c = {}) {
    const keys = ["fail", "pass", "indeterminate", "not_applicable"];
    return (
      `判定 ${c.total ?? keys.reduce((n, k) => n + (c[k] || 0), 0)} 处　` +
      keys
        .filter((k) => c[k])
        .map((k) => `${S[k]} ${c[k]}`)
        .join("　")
    );
  }
  function checkBlock(c,catNumber,index,override){
    const block=E('article','ck');block.dataset.checkBlock=catNumber+':'+index;
    const heading=E('div','ckh'),name=append(E('span','ckn'),E('b','',c.display_name));if(c.context){const ctx=E('span','i2 f12',` · ${c.context}`);ctx.style.fontWeight='400';name.append(ctx);}append(heading,name,countLabel(c.counts));
    if(c.requirement){
      heading.append(E('span','pill','要求 '+c.requirement));
      const reqRow=E('div','rt ck-req-row');reqRow.hidden=true;
      append(reqRow,E('span','tag','要求'),append(E('div'),E('p','',c.requirement)));
      block.append(heading,reqRow);
    }else block.append(heading);
    if(c.reference_category_number){const target=link('判定分布与规则说明见对应类别','category',c.reference_category_number);target.dataset.categoryDetailsPage='1';block.append(target);return block;}
    const body=E('div','ckb'),refs=E('div','cps'),allIssues=arr(c.issue_numbers);
    refs.dataset.totalIssues=String(allIssues.length);
    allIssues.slice(0,12).forEach(n=>{const item=issueByNumber(n),a=link('','issue',n);a.className='cp';append(a,E('span','pn',num(n)),document.createTextNode(item?.part_name||''));refs.append(a);});
    const pageNumber=c.reference_card_page||c.reference_issue_page||issueByNumber(allIssues[0])?.reference_page;
    const isMapBlock=allIssues.length>0&&allIssues.every(n=>{const iss=issueByNumber(n);return iss&&evidence[iss.image_index]?.location_kind==='issue_map';});
    const unitLabel=isMapBlock?'定位图':'问题卡';
    const cardPage=E('span','cpg',pageNumber?`${unitLabel} 第 ${pageNumber} 页`:`${unitLabel} 第 000 页`);
    if(isMapBlock)cardPage.dataset.isIssueMap='1';
    if(!pageNumber&&allIssues.length){cardPage.dataset.cardPageIssue=String(allIssues[0]);cardPage.dataset.cardPageIssues=allIssues.join(',');}
    refs.append(cardPage);append(body,chart(c.distribution,true),refs);block.append(body);
    const texts=override||[{label:'规则说明',text:c.rule_explanation||''},{label:'规则建议',text:c.rule_advice||''}];for(const t of texts){if(!t.text)continue;const row=E('div','rt'),lines=E('div');String(t.text).split(/\n+/).filter(Boolean).forEach(s=>lines.append(E('p','',s)));append(row,E('span','tag',t.label),lines);block.append(row);}
    if(c.continues_on_next_page){const next=link('本检查续见后页','check-next',catNumber+':'+index);next.className='f11 check-continuation';block.append(next);}return block;
  }

  function pairedCoverageCounts(items){
    const [unsupported,absent]=items;
    return items.length===2 && unsupported.state==='unsupported' && absent.state==='absent' &&
      unsupported.evaluation_count===0 && !unsupported.check_range && arr(unsupported.gap_group_numbers).length===1;
  }
  function otherChecks(items,compact=false){
    if(compact){
      const x=E('div','other-checks-compact f11 i2');x.dataset.compactOther='true';
      // Keep model and judgment columns at the original width when showing separate coverage states.
      const split=items.length>=4 && items.some(i=>i.state==='unsupported') && items.some(i=>i.state==='absent');
      if(!split)x.append(E('b','','本类其他检查：'));
      const names={incomplete:'有未完成',indeterminate:'无法判定',pass:'已通过',unsupported:'平台暂不支持',not_applicable:'本次不适用',absent:'无对应结构',unconfirmed:'无法确认'};
      const space=split?'':' ';
      items.forEach((item,i)=>{if(i)x.append(document.createTextNode('、'));x.append(document.createTextNode((names[item.state||item.status]||labelState(item.state||item.status))+space+(item.count??arr(item.checks).length)+space+'项'));});
      const refs=[...new Set(items.flatMap(item=>[...arr(item.gap_group_numbers),...arr(item.checks).flatMap(check=>arr(check.gap_group_numbers))]))];
      if(refs.length||items.some(i=>['incomplete','indeterminate','unsupported','not_applicable'].includes(i.state||i.status))){
        const ref=link('见第 000–000 页','gap-summary','first');ref.dataset.gapGroups=refs.join(' ');
        x.append(document.createTextNode('，'),ref);
      }
      return x;
    }
    const x=E('div','oc');x.append(E('div','och','本类其他检查'));
    if(pairedCoverageCounts(items)){
      const [unavailable,absent]=items;
      // Keep both counts together. See names in the coverage chapter.
      x.classList.add('named-other-checks');
      const ref=link('见第 000–000 页','gap-summary','first');
      ref.dataset.gapGroups=arr(unavailable.gap_group_numbers).join(' ');
      append(x,E('span','other-check-name i3','无对应结构'),
        E('span','other-check-status i3',absent.count+' 项　平台暂不支持 '+unavailable.count+' 项'),
        append(E('span','other-check-refs f11'),ref));
      return x;
    }
    for(const item of items){
      const state=item.state||item.status,cl={incomplete:'i',indeterminate:'i',pass:'ok',unsupported:'u',not_applicable:'na'}[state]||'i';
      if(Array.isArray(item.checks)){
        x.classList.add('named-other-checks');
        const checks=arr(item.checks),count=item.count??checks.length;
        if(state==='absent'||state==='unconfirmed'){
          const refs=E('span','other-check-refs f11');
          if(state==='unconfirmed'){
            const ref=link('见第 000–000 页','gap-summary','first');
            ref.dataset.gapGroups=arr(item.gap_group_numbers).join(' ');
            refs.append(ref);
          }
          append(x,E('span','other-check-name i3',state==='absent'?'无对应结构':'无法确认'),
            E('span','other-check-status i3',count+' 项'),refs);
          continue;
        }
        const cell=E('span','other-check-status i2',({incomplete:'有未完成',indeterminate:'无法判定',pass:'已通过',unsupported:'平台暂不支持',not_applicable:'本次不适用'})[state]||labelState(state));
        if(state==='pass')cell.append(document.createTextNode(` · 判定 ${item.evaluation_count??checks.reduce((n,c)=>n+(c.evaluation_count||0),0)} 处`));
        else cell.append(document.createTextNode(` ${count} 项`));
        if(item.check_range)cell.append(E('span','f11 i3',` · 本页 ${item.check_range[0]}–${item.check_range[1]} 项`));
        const name=E('span','other-check-name');checks.forEach((check,index)=>{
          if(index)name.append(document.createTextNode('、'));
          name.append(document.createTextNode(check.name));
          if(arr(check.reasons).length)name.append(E('span','other-check-reason i3 f11','（'+check.reasons.join('；')+'）'));
        });
        const refs=E('span','f11 i3 other-check-refs');
        for(const n of [...new Set(checks.flatMap(check=>arr(check.gap_group_numbers)))]){if(refs.childNodes.length)refs.append(document.createTextNode('、'));refs.append(link('未完成与覆盖缺口 第 000 页','gap',n));}
        append(x,cell,name,refs);
      }else{
        // Earlier explicit visual fixtures have only an aggregate row.
        const text=E('span','',item.text||item.display_name||item.reason||'');if(item.description)append(text,document.createTextNode('　'),E('span','i3',item.description));
        append(x,append(E('span','ocs'),state==='absent'?null:E('i','sq '+cl),document.createTextNode(item.kind_label||({incomplete:'有未完成',pass:'已通过',not_applicable:'本次不适用',absent:'无对应结构'}[state]||labelState(state)))),text,E('span','f11 i3',item.page_text||''));
      }
    }return x;
  }

  function flattenGroups(issue) {
    const out = [];
    arr(issue.condition_groups).forEach((group, gi) =>
      arr(group.conditions).forEach((row, ri) =>
        out.push({
          group: gi,
          row: ri,
          group_label: group.label || `第 ${gi + 1} 组`,
          logic_text: group.logic_text || "",
          group_unmet_count: group.group_unmet_count ?? 0,
          group_total: group.conditions.length,
          label: row.label || "",
          measured_text: row.measured_text ?? "",
          requirement_text: row.requirement_text ?? "",
          state: row.state || "",
          text: row.text === labelState(row.state) ? "" : row.text || "",
          actual: row.actual,
          expected: row.expected,
          operator: row.operator,
          unit: row.unit,
          basis_text: row.basis_text || '',
          chart: row.chart,
          axis: row.axis,
          display_decimals: row.display_decimals,
          threshold_labels: row.threshold_labels,
          fragment: 0,
        }),
      ),
    );
    arr(issue.notes).forEach((note, i) =>
      out.push({
        group: -1,
        row: i,
        group_label: "说明",
        logic_text: "",
        group_unmet_count: 0,
        group_total: issue.notes.length,
        label: "",
        measured_text: "",
        requirement_text: "",
        state: "",
        text: typeof note === "string" ? note : note.text || "",
        fragment: 0,
      }),
    );
    return out;
  }
  function panels(rows, options={}) {
    const box=E('div','condition-panels'); let cur,grid,group=null;
    for (const r of rows) {
      if (r.group<0) {
        const line=E('div','v g4 flow-fact');
        if (r.label||r.measured_text||r.requirement_text) line.append(E('div','f12',[r.label,r.measured_text,r.requirement_text].filter(Boolean).join('　')));
        if(r.text)line.append(paragraph(r.text,'f11 i2'));
        if(r.chart)line.append(chart(r.chart));
        box.append(line);continue;
      }
      if(group!==r.group){
        group=r.group;cur=E('div','wg condition-panel');
        const same=rows.filter(x=>x.group===r.group),all=arr(options.page_rows).filter(x=>x.group===r.group),first=Math.min(...same.map(x=>x.row))+1,last=Math.max(...same.map(x=>x.row))+1;
        const across=all.length&&first>Math.min(...all.map(x=>x.row))+1;
        const caption=across?r.group_label+'（接左栏）':r.group_label+(options.continued?'（续）':r.logic_text?' · '+r.logic_text:'');
        append(cur,append(E('div','wgh'),E('span','',caption),E('span','i3',across?`第 ${first}–${last} 条`:`未满足 ${r.group_unmet_count} 项`)));
        if(!across&&(first!==1||last!==r.group_total)){
          const pfirst=all.length?Math.min(...all.map(x=>x.row))+1:first,plast=all.length?Math.max(...all.map(x=>x.row))+1:last;
          cur.append(E('div','wgr condition-range',`本页第 ${pfirst}–${plast} 条，共 ${r.group_total} 条`));
        }
        grid=E('div','ckl'+(options.dense?' dn':''));cur.append(grid);box.append(cur);
      }
      if(r.text&&!r.label&&!r.measured_text&&!r.requirement_text){cur.append(paragraph(r.text));if(r.chart)cur.append(chart(r.chart));continue;}
      const ok=r.state==='pass'?' ok':'',label=E('span','cn'+ok,r.label+(r.fragment?'（续）':''));if(r.requirement_text)label.append(E('span','num',' '+r.requirement_text));
      const value=E('span','cv'+ok,r.measured_text),state=E('span','cs'+ok,r.state==='fail'?'未满足':r.state==='pass'?'满足':labelState(r.state));
      const families=['"Barlow","Noto Sans SC",sans-serif','"Outfit","Noto Sans SC",sans-serif'],weight=r.state==='pass'?400:600;
      // Measure with the loaded face and tabular digits, unlike canvas defaults.
      const key=JSON.stringify([weight,r.measured_text||'']);panels.valueWidths||=new Map();
      if(!panels.valueWidths.has(key)){
        const widths=families.map(family=>{const probe=value.cloneNode(true);probe.style.cssText=`position:absolute;width:max-content;white-space:nowrap;font-family:${family};font-weight:${weight};font-size:14px;font-variant-numeric:tabular-nums;`;
          measure.append(probe);const width=probe.getBoundingClientRect().width;probe.remove();return width;});
        panels.valueWidths.set(key,Math.max(...widths));
      }
      const valueWidth=panels.valueWidths.get(key),columnWidth=options.dense?50:46;
      // Keep all the units intact. Measure long values on their own row.
      if(valueWidth>columnWidth+6){
        label.style.gridColumn='1';const plot=miniChart(r,options.dense?84:96);plot.style.gridColumn='2';state.style.gridColumn='3 / 5';
        value.style.gridColumn='1 / -1';value.style.textAlign='left';value.style.whiteSpace='normal';
        append(grid,label,plot,state,value);
      }else{
        // A short value can use up to 6px of the prescribed 8px right gap,
        // preserving at least 2px before the state column and all plot spacing.
        if(valueWidth>columnWidth){value.style.width='max-content';value.style.justifySelf='start';}
        append(grid,label,miniChart(r,options.dense?84:96),value,state);
      }
      if(r.basis_text||r.text){const note=paragraph([r.basis_text,r.text].filter(Boolean).join('；'),'f11 i2');note.style.gridColumn='1/-1';grid.append(note);}
    }
    return box;
  }

  function presentationIssue(issue){
    const groups=arr(issue.condition_groups),row=groups.length===1&&arr(groups[0].conditions).length===1?groups[0].conditions[0]:null;
    if(!row)return issue;
    let model=row.chart?.kind==='range'?row.chart:arr(issue.judgment?.rows).length===1?issue.judgment.rows[0].chart:null;
    if(!model&&issue.judgment?.kind==='range'&&finite(row.actual)&&
      issue.judgment.axis?.unit===(row.unit||'')&&arr(issue.judgment.points).some(p=>p.value===row.actual))model=issue.judgment;
    if(!model){
      const interval=row.operator==='between'&&finite(row.expected?.lower)&&finite(row.expected?.upper)?row.expected:null,
        thresholds=interval?[interval.lower,interval.upper]:finite(row.expected)?[row.expected]:[],
        actual=finite(row.actual)?row.actual:arr(issue.measured).find(m=>m.label===row.label)?.value;
      if(!thresholds.length||!finite(actual))return issue;
      const lo=Math.min(actual,...thresholds),hi=Math.max(actual,...thresholds),pad=(hi-lo||Math.max(Math.abs(hi),1))*.15,
        axis={min:row.axis?.min??Math.min(0,lo-pad),max:row.axis?.max??hi+pad,unit:row.unit||'',...(row.display_decimals!==undefined?{display_decimals:row.display_decimals}:{})},
        greater=['>','>=','gt','gte','ge'].includes(row.operator);
      model={kind:'range',operator:row.operator,axis,thresholds:thresholds.map(value=>({value,...(arr(row.threshold_labels).find(t=>t.value===value)||{})})),
        bands:interval?[{from:interval.lower,to:interval.upper}]:[{from:greater?thresholds[0]:null,to:greater?null:thresholds[0]}],
        points:[{value:actual,state:row.state||'fail',text:row.measured_text,issue_number:issue.number}]};
    }
    const notes=[...arr(issue.notes)];if(row.text&&row.text!==labelState(row.state)&&!notes.some(n=>(typeof n==='string'?n:n.text)===row.text))notes.push(row.text);
    return {...issue,condition_groups:[],judgment:model,requirement_text:row.requirement_text||issue.requirement_text,
      measured:arr(issue.measured).length?issue.measured:[{label:row.label,value:row.actual,text:row.measured_text,unit:row.unit}],
      context_label:row.basis_text?'基准':issue.context_label||'适用条件',context:row.basis_text?.replace(/^基准[：:]\s*/u,'')||issue.context||'',
      basis_text:row.basis_text?'':issue.basis_text,notes};
  }

  function facts(issue,flowFields=[]){
    issue=presentationIssue(issue);
    const x=E('div','stat3 card-facts'),groups=arr(issue.condition_groups),isMulti=groups.length>0;
    const text=m=>m.text??`${val(m.value)}${m.unit?' '+m.unit:''}`;
    const normalized=s=>String(s??'').replace(/\s+/gu,' ').trim();
    // A condition is already a labelled measurement. Reuse it only when every
    // public identity/value field agrees; differing units or context stay visible.
    const measures=arr(issue.measured).filter(m=>!groups.some(g=>arr(g.conditions).some(r=>
      normalized(r.label)===normalized(m.label)&&normalized(r.measured_text)===normalized(text(m))&&
      (m.value===undefined||r.actual===undefined||m.value===r.actual)&&
      (r.unit??'')===(m.unit??'')&&JSON.stringify(r.context??null)===JSON.stringify(m.context??null))));
    let entries;
    if(issue.facts_labels){
      if(flowFields.includes('facts'))return x;
      entries=arr(issue.facts_values).map((value,i)=>({label:issue.facts_labels[i]||'',value,index:i}));
    }else if(isMulti){
      entries=flowFields.includes('measured')||!measures.length?[]:[{label:'实测',value:measures.map(m=>[m.label,text(m)].filter(Boolean).join(' ')).join('；'),index:0}];
    }else{
      entries=[{field:'measured',label:'实测',value:measures.map(text).join('；')||'—',index:0},
        {field:'requirement_text',label:'要求',value:issue.requirement_text||'—',index:1},
        {field:'context',label:issue.context_label||'适用条件',value:issue.context||'',index:2}]
        .filter(e=>!flowFields.includes(e.field)&&(e.field!=='context'||e.value));
    }
    if(!entries.length)return x;
    if(entries.length!==3)x.style.gridTemplateColumns=`repeat(${Math.min(entries.length,3)},minmax(0,1fr))`;
    for(let offset=0;offset<entries.length;offset+=3){
      const row=entries.slice(offset,offset+3);
      row.forEach(e=>x.append(E('span','k',e.label)));
      row.forEach(e=>x.append(E('span',isMulti||e.index===0?'vv big':e.index===1?'vv':'tx',e.value)));
    }
    return x;
  }

  function groupConclusion(groups) {
    if (!groups.every(group => group.group_unmet_count > 0)) return '存在未满足的条件';
    const count = '两三四五六七八九十'[groups.length - 2] || `${groups.length} `;
    return `${count}组都有未满足的条件`;
  }

  function groupLogic(issue, groups) {
    return groups.length > 1 ? '满足任一组' : issue.logic_text || '须同时满足';
  }

  function card(issue,part,measurement=false){
    issue=presentationIssue(issue);
    const root=E('article','card issue-card'+(part.span===2?' wide':part.span===3?' full':'')+(measurement?' measure-card':''));
    root.dataset.span=part.span;root.dataset.issue=issue.number;root.dataset.part=part.part||1;
    const head=E('div','h jb ac card-head'),left=E('div','h ac g8 card-identity');
    append(left,E('span','pn solid lg2',num(issue.number)),append(E('div','v card-identity-text'),E('span','b7 f14',issue.part_name),E('span','f12 i2 card-check-name',issue.check_name+(part.continued?'（续）':''))));
    const right=E('span','h ac g8 card-location');right.append(locationBadge(issue));if(part.total>1)right.append(E('span','cpt num',`${part.part}/${part.total}`));append(head,left,right);root.append(head);
    const main=E('div','card-main');root.append(main);
    const groups=arr(issue.condition_groups),pageRows=arr(part.columns).flat().concat(arr(part.rows)),notesInRows=pageRows.some(r=>r.group<0);
    const notes=()=>{const box=E('div','v g4 card-notes');if(issue.summary_text&&!arr(part.flow_fields).includes('summary_text')){const summary=E('div','f12',issue.summary_text);for(const token of summary.querySelectorAll('.number-unit'))if(/^\s*项/u.test(token.nextSibling?.textContent||''))token.classList.add('num');box.append(summary);}if(!notesInRows)for(const note of arr(issue.notes))box.append(paragraph(typeof note==='string'?note:note.text,'f11 i2'));return box;};
    const summary=()=>{
      const box=E('div','card-summary');
      if(groups.length){
        const logic=issue.logic_text||issue.judgment?.text||groupLogic(issue,groups),row=append(E('div','h ac g8'),E('span','tag',logic));
        if(groups.length===1&&groups[0].hint)row.append(E('span','f11 i3',groups[0].hint));box.append(row);
        if(groups.length>1&&!(part.span===1&&groups.reduce((n,g)=>n+arr(g.conditions).length,0)<=3)){const conclusion=E('div','b7 f16',issue.judgment?.result_text||groupConclusion(groups));conclusion.style.lineHeight='1.4';box.append(conclusion);}
      }else if(!arr(part.flow_fields).includes('judgment')){
        if(issue.gate)box.append(append(E('div','jt'),tierStrip(issue.gate),chart(issue.judgment,false,part.chart_variant)));
        else box.append(chart(issue.judgment,false,part.chart_variant));
      }
      const f=facts(issue,part.flow_fields);if(f.childNodes.length)box.append(f);
      return box;
    };
    const picture=()=>{
      if(issue.image_index===null||issue.image_index===undefined){const p=append(E('div','empty f12 card-first-image'),E('span','b6','本项无法在模型上标出位置'),E('span','',`请按部位名称“${issue.part_name}”在模型中查找`));p.style.lineHeight='1.7';return p;}
      const p=image(issue.image_index,'未提供可靠局部图','vis image-box card-first-image');if(part.image_height)p.style.height=`calc(${part.image_height}*var(--u))`;return p;
    };
    const continuation=()=>E('div','nxt mt-a continuation-note',`接下页：还有 ${part.remaining} 条，其中未满足 ${part.remaining_unmet} 条`);
    if(part.continued&&pageRows.length){const first=pageRows.find(r=>r.group>=0);if(first)main.append(E('div','f12 i2',`${groupLogic(issue,groups)} › ${first.group_label}（续） · ${first.logic_text||'须同时满足'}`));}
    if(part.span===3){
      const cols=E('div','ftop full-columns'+(part.continued?' continued':''));
      if(!part.continued){const left=append(E('div','fcol full-column'),picture(),summary());const n=notes();if(issue.summary_text&&!arr(part.flow_fields).includes('summary_text')&&n.firstElementChild)left.append(n.firstElementChild);if(n.childNodes.length){n.classList.add('mt-a');left.append(n);}cols.append(left);}
      arr(part.columns).forEach((rows,i)=>{
        const pan=panels(rows,{dense:true,page_rows:pageRows,continued:part.continued}),col=append(E('div','fcol full-column'),pan);pan.classList.add('fill-panels');pan.lastElementChild?.classList.add('f1');
        if(part.remaining&&i===part.columns.length-1)pan.lastElementChild?.append(continuation());cols.append(col);
      });main.append(cols);
    }else{
      if(!part.continued){
        if(part.span===2){const sum=summary();sum.classList.add('wsum');const n=notes();if(n.childNodes.length){n.classList.add('mt-a');sum.append(n);}main.append(append(E('div','wtop card-wide-top'),picture(),sum));}
        else append(main,picture(),summary());
      }
      if(arr(part.rows).length){const ps=panels(part.rows,{dense:part.continued,continued:part.continued}),unique=[...new Set(part.rows.filter(r=>r.group>=0).map(r=>r.group))];
        if(part.span===1&&part.rows.length<=3&&!part.continued){ps.classList.add('compact-conditions');if(unique.length===1)ps.querySelector('.wgh')?.remove();}
        main.append(ps);
      }
      if(!part.continued&&part.span===1){if(issue.basis_text&&!arr(part.flow_fields).includes('basis_text'))main.append(E('div','f11 i2',issue.basis_text));const n=notes();if(n.childNodes.length)main.append(n);}
      if(part.remaining)main.append(continuation());
    }
    const others=arr(issue.category_numbers).filter(n=>String(n)!==String(issue.primary_category_number));
    const ref=link('','check',issue.primary_category_number+':'+issue.check_block_index);ref.dataset.pageOnly='true';if(issue.reference_rule_page)ref.dataset.displayPage=issue.reference_rule_page;
    const reference=append(E('span'),document.createTextNode('规则说明 '),ref);
    root.append(append(E('div','h jb f11 i3 mt-a card-bottom'),E('span','',others.length?'同属 '+others.map(n=>cats.find(c=>String(c.number)===String(n))?.name||'').join('、'):''),reference));return root;
  }

  function width(span) {
    return CELL * span + GAP * (span - 1);
  }
  function cardHeight(issue, part) {
    const node = card(issue, part, true);
    return measureElement(node, width(part.span));
  }
  function breakRow(row, maxHeight) {
    // Split one genuinely over-page paragraph by complete text prefixes. No facts
    // or logical rows disappear; following fragments retain the same row identity.
    const fields = [
      "label",
      "measured_text",
      "requirement_text",
      "text", "basis_text",
    ].filter((k) => k === "text" || Array.from(row[k] || "").length > 80);
    let rest = { ...row },
      chunks = [];
    while (fields.some((k) => rest[k])) {
      if (measureElement(panels([rest],{dense:true,continued:true}), 360) <= maxHeight) {
        chunks.push(rest);
        break;
      }
      let lo = 1,
        hi = Math.max(...fields.map((k) => Array.from(rest[k] || "").length)),
        best = 0;
      while (lo <= hi) {
        const mid = Math.floor((lo + hi) / 2),
          candidate = { ...rest };
        fields.forEach(
          (k) =>
            (candidate[k] = Array.from(rest[k] || "")
              .slice(0, mid)
              .join("")),
        );
        if (measureElement(panels([candidate],{dense:true,continued:true}), 360) <= maxHeight) {
          best = mid;
          lo = mid + 1;
        } else hi = mid - 1;
      }
      // Prefer a paragraph boundary, otherwise keep the measured full prefix.
      // A shorter page must still consume text and preserve the original order.
      best=Math.max(1,best);
      const paragraph=fields.map(k=>Array.from(rest[k]||'').slice(0,best).join('').lastIndexOf('\n')+1).filter(n=>n>best/2);
      if(paragraph.length)best=Math.max(...paragraph);
      const piece = { ...rest };
      fields.forEach((k) => {
        const chars = Array.from(rest[k] || "");
        piece[k] = chars.slice(0, best).join("");
        rest[k] = chars.slice(best).join("");
      });
      chunks.push(piece);
      // A plot is one fact, not a repeated decoration on every text fragment.
      if(rest.chart)delete rest.chart;
      rest.fragment = (rest.fragment || 0) + 1;
    }
    warnings.push("单条条件超过整页，已按完整文本行续接并保留条件上下文。");
    return chunks.length ? chunks : [row];
  }
  function packColumns(rows, count, limit) {
    let remaining = rows.slice(),
      columns = [];
    for (let col = 0; col < count && remaining.length; col++) {
      let take = 0;
      for (let n = 1; n <= remaining.length; n++) {
        if (measureElement(panels(remaining.slice(0, n),{dense:true,continued:true}), 360) <= limit)
          take = n;
        else break;
      }
      if (!take) {
        remaining.splice(0, 1, ...breakRow(remaining[0], limit));
        take = 1;
      }
      // Prefer complete groups, then 3/2/1 logical rows around a split.
      const boundary =
        remaining
          .slice(0, take)
          .findLastIndex(
            (r, i) =>
              i + 1 < remaining.length && remaining[i + 1].group !== r.group,
          ) + 1;
      if (boundary > 0 && boundary < take) take = boundary;
      else if (
        take < remaining.length &&
        remaining[take - 1]?.group === remaining[take]?.group
      ) {
        for (const minimum of [3, 2, 1]) {
          let candidate = take;
          const group = remaining[take].group;
          const before = remaining
              .slice(0, take)
              .filter((x) => x.group === group).length,
            after = remaining
              .slice(take)
              .filter((x) => x.group === group).length;
          if (before >= minimum && after >= minimum) break;
          if (after < minimum && before > minimum) candidate -= minimum - after;
          if (
            candidate > 0 &&
            remaining.slice(0, candidate).filter((x) => x.group === group)
              .length >= minimum
          ) {
            take = candidate;
            break;
          }
        }
      }
      columns.push(remaining.splice(0, take));
    }
    return { columns, remaining };
  }
  function issueParts(issue) {
    issue=presentationIssue(issue);
    let remaining = flattenGroups(issue),
      parts = [],
      continued = false,
      flowFields = [],
      flow = [];
    const addFlow = (field, label, values) => {
      if(flowFields.includes(field)||!values.length)return;
      flowFields.push(field);
      const group = -10 - flowFields.length;
      values.forEach((value, row) =>
        flow.push({
          group,
          row,
          group_label: label,
          logic_text: "",
          group_unmet_count: 0,
          group_total: values.length,
          label: "",
          measured_text: "",
          requirement_text: "",
          state: "",
          text: "",
          fragment: 0,
          ...value,
        }),
      );
    };
    const groups=arr(issue.condition_groups),conditionRows=groups.flatMap(g=>arr(g.conditions));
    const measureText=m=>m.text??`${val(m.value)}${m.unit?' '+m.unit:''}`;
    const normalized=s=>String(s??'').replace(/\s+/gu,' ').trim();
    const extraMeasures=arr(issue.measured).filter(m=>!conditionRows.some(r=>
      normalized(r.label)===normalized(m.label)&&normalized(r.measured_text)===normalized(measureText(m))&&
      (m.value===undefined||r.actual===undefined||m.value===r.actual)&&
      (r.unit??'')===(m.unit??'')&&JSON.stringify(r.context??null)===JSON.stringify(m.context??null)));
    const judgmentRows=arr(issue.judgment?.rows||issue.judgment?.tiers||issue.judgment?.conditions);
    if(groups.length&&judgmentRows.length){
      // The compact condition strip replaces an equivalent detailed plot only;
      // independent criteria/charts must remain in the continuation stream.
      const extra=judgmentRows.filter(r=>!groups.some((g,i)=>arr(g.conditions).some(c=>
        (r.label===c.label||r.label===`${g.label||`条件组${i+1}`} · ${c.label}`)&&
        r.measured_text===c.measured_text&&r.requirement_text===c.requirement_text&&
        (r.state||'')===(c.state||'')&&!r.text&&
        (r.chart?.axis?.unit??r.unit??'')===(c.unit??'')&&
        JSON.stringify(r.context??null)===JSON.stringify(c.context??null)&&
        (!r.chart||r.chart.kind==='range'&&arr(r.chart.points).every(p=>p.value===c.actual))
      )));
      if(extra.length)addFlow('judgment','判定图',extra.map(r=>({...r,chart:r.chart})));
    }
    if(arr(issue.facts_values).length>3)addFlow('facts','补充事实',issue.facts_values.map((value,i)=>({label:issue.facts_labels?.[i]||'',text:value})));
    // Measure the real summary with the final fonts. Move overflowing fields
    // into the same continuation stream instead of clipping the left column.
    if ((issue.requirement_text || "").length > 240)
      addFlow("requirement_text", "要求", [{ text: issue.requirement_text }]);
    for (const field of [
      "judgment",
      "measured",
      "requirement_text",
      "context",
      "facts", "summary_text", "basis_text",
    ]) {
      if (
        cardHeight(issue, {
          span: 3,
          columns: [[], []],
          flow_fields: flowFields,
        }) <= BODY
      )
        break;
      if (flowFields.includes(field)) continue;
      if (field === "judgment" && issue.judgment) {
        const model = issue.judgment,
          rows = arr(model.rows || model.tiers || model.conditions);
        const values = [];
        if (model.label) values.push({ text: model.label });
        if (model.text && model.text !== model.label)
          values.push({ text: model.text });
        if (rows.length)
          rows.forEach((row) =>
            values.push({
              label: row.label || "",
              text: row.text || "",
              measured_text: row.measured_text || "",
              requirement_text: row.requirement_text || "",
              state: row.state || "",
              chart: row.chart,
            }),
          );
        else values.push({ chart: model });
        addFlow(field, "判定图", values);
      } else if (field === "measured" && (groups.length?extraMeasures:arr(issue.measured)).length)
        addFlow(
          field,
          "实测",
          (groups.length?extraMeasures:arr(issue.measured)).map((m) => ({
            label: m.label || "",
            measured_text:
              m.text ?? `${val(m.value)}${m.unit ? " " + m.unit : ""}`,
          })),
        );
      else if(field==='facts'&&arr(issue.facts_values).length)
        addFlow(field,'补充事实',issue.facts_values.map((value,i)=>({label:issue.facts_labels?.[i]||'',text:value})));
      else if (issue[field])
        addFlow(field, ({context:'适用条件',summary_text:'说明',basis_text:'基准'})[field]||'要求', [
          { text: issue[field] },
        ]);
    }
    remaining = flow.concat(remaining);
    while (true) {
      let selected;
      for (const span of [1, 2]) {
        const part = {
          span,
          rows: remaining,
          continued,
          flow_fields: flowFields,
        };
        if (cardHeight(issue, part) <= BODY) {
          selected = part;
          break;
        }
      }
      if (selected) {
        parts.push(selected);
        break;
      }
      const count = continued ? 3 : 2,
        empty = {
          span: 3,
          columns: Array.from({ length: count }, () => []),
          continued,
          flow_fields: flowFields,
        };
      const overhead = cardHeight(issue, empty),
        reserved = cardHeight(issue, {
          span: 3,
          columns: [],
          continued: true,
          remaining: 1,
          remaining_unmet: 1,
        });
      let available = Math.max(80, BODY - reserved - 2),
        packed,
        part;
      for (let attempt = 0; attempt < 12; attempt++) {
        packed = packColumns(remaining, count, available);
        part = {
          ...empty,
          columns: packed.columns,
          remaining: packed.remaining.length ? 1 : 0,
          remaining_unmet: 1,
        };
        let overflow = cardHeight(issue, part) - BODY;
        if (overflow <= 0) break;
        available = Math.max(50, available - overflow - 2);
      }
      // Geometry retains its 3:2 frame. Overflowing textual summaries have
      // already moved into rows; never abort a whole fact report for pagination.
      if(overhead>BODY+1)warnings.push('本项固定标题或定位说明较长，已保留全部内容并续接。');
      if (!packed.columns.length) {
        parts.push(part);
        break;
      }
      remaining = packed.remaining;
      const originals = new Map();
      remaining.forEach((r) => originals.set(r.group + ":" + r.row, r));
      part.remaining = originals.size;
      part.remaining_unmet = [...originals.values()].filter(
        (r) => r.group >= 0 && r.state === "fail",
      ).length;
      parts.push(part);
      if (!remaining.length) break;
      continued = true;
    }
    parts.forEach((p, i) => {
      p.part = i + 1;
      p.total = parts.length;
    });
    return parts;
  }
  function cover() {
    const body=E('div','h f1 cover-body'),col=E('div','v cover-column');col.style.cssText='flex:0 0 46%;padding:calc(12*var(--u)) calc(36*var(--u)) calc(4*var(--u)) 0';
    const model=image(R.cover_image_index??D.cover_image_index??R.overview_image_index??D.overview_image_index,'整件模型','vis image-box cover-model');model.id='coverModel';model.style.cssText='flex:1;margin:calc(-32*var(--u)) calc(-56*var(--u)) calc(-24*var(--u)) 0;border-radius:0';
    // Spec Rev-10 §3.1: Cover shows neutral part only — no issue highlights, no location legend, no x-ray toggle.
    const coverHint=E('div','hint ctl','拖动旋转 · 双指缩放 · 双击复位');
    append(model,coverHint);
    append(body,col,model);col.append(E('div','eb','DFM 可制造性分析报告'));
    const name=E('div','b7 cvt cover-title');name.style.cssText='font-size:calc(48*var(--u));line-height:1.18;margin-top:calc(68*var(--u));letter-spacing:.01em';const tokens=arr(R.display_name_tokens);if(tokens.length&&tokens.join('')===R.display_name)tokens.forEach((t,i)=>{if(i)name.append(E('wbr'));name.append(document.createTextNode(t));});else name.textContent=R.display_name;
    append(col,name,E('div','f15 i2 cover-subtitle','注塑件可制造性检查'));col.lastElementChild.style.marginTop='calc(8*var(--u))';
    const fields=E('div','cover-fields');fields.style.cssText='display:grid;grid-template-columns:1fr 1fr;gap:calc(16*var(--u)) calc(24*var(--u));margin-top:calc(44*var(--u))';
    for(const[label,value]of[['工艺',R.process||'未提供'],['分析日期',R.analysis_date],['规则集',R.ruleset_label],['报告号',R.public_id]]){const l=E('span','f11 i3',label);l.style.letterSpacing='.12em';fields.append(append(E('div','v g4'),l,E('span','f14 value'+(['报告号','分析日期'].includes(label)?' num':''),value)));}col.append(fields);
    if(R.local_revision){const rev=E('div','f12 i2',`本地修订 ${R.local_revision}${R.saved_date?' · '+R.saved_date+' 保存':''}`);rev.style.marginTop='calc(20*var(--u))';col.append(rev);}return page('cover','','',body);
  }

  function fitCover(stage) {
    const before = document.documentElement.dataset.theme;
    measure.append(stage);
    const name = stage.querySelector(".cover-title"),
      col = stage.querySelector(".cover-column"),
      last = stage.querySelector(".cover-fields");
    let result;
    for (const [size, max] of [
      [48, 6],
      [36, 8],
    ]) {
      let top = 68,
        valid = true;
      for (const theme of ["light", "dark"]) {
        document.documentElement.dataset.theme = theme;
        name.style.fontSize = size + "px";
        name.style.marginTop = "68px";
        const lines = Math.round(
          name.getBoundingClientRect().height / (size * 1.18),
        );
        top = Math.min(
          top,
          Math.max(
            8,
            68 -
              Math.max(
                0,
                last.getBoundingClientRect().bottom -
                  col.getBoundingClientRect().bottom +
                  4,
              ),
          ),
        );
        if (lines > max) valid = false;
      }
      name.style.marginTop = top + "px";
      for (const theme of ["light", "dark"]) {
        document.documentElement.dataset.theme = theme;
        if (
          last.getBoundingClientRect().bottom >
          col.getBoundingClientRect().bottom - 3
        )
          valid = false;
      }
      if (valid) {
        result = { font_size: size, margin_top: top };
        break;
      }
    }
    document.documentElement.dataset.theme = before;
    stage.remove();
    if (!result) throw Error("报告显示名超出封面；请缩短报告显示名");
    return result;
  }
  function overview(rowNumbers){
    const ovIdx=R.overview_image_index??D.overview_image_index;
    const body=E('div','v f1 g8'),row=E('div','h f1 g32'),left=E('div','v'),right=image(ovIdx,'全部问题的位置','vis image-box',{inlineLegendNote:true});row.id='ovBody';row.style.marginTop='calc(4*var(--u))';left.style.cssText='flex:0 0 calc(700*var(--u));gap:calc(8*var(--u))';right.id='ovModel';right.style.flex='1';append(body,row);append(row,left,right);
    const ec=D.counts?.evaluations||{},cc=D.counts?.checks||{},sc=cc.status_counts||{fail:cc.failed||0,incomplete:cc.incomplete||0,pass:cc.passed||0,unsupported:cc.unsupported||0,absent:cc.absent||0};
    append(left,append(E('div','h ab jb'),E('span','f12 b7','判定结果'),E('span','f11 i3',`按判定次数　合计 ${ec.total||0} 次`)));
    const kpis=E('div','h');kpis.id='ovKpi';for(const[state,key]of[['fail','f'],['indeterminate','i'],['pass','p'],['not_applicable','n']]){const kp=E('div','kp'),lab=E('div','lab'),bar=E('i');kp.dataset.k=key;bar.style.width=(ec.total?(ec[state]||0)/ec.total*100:0)+'%';lab.append(E('span',state==='fail'?'st fail':state==='indeterminate'?'st ind':'',S[state]));append(kp,lab,append(E('div','val'+(['pass','not_applicable'].includes(state)?' i3':'')),document.createTextNode(String(ec[state]||0)),E('span','unit','次')),append(E('div','kb'),bar));kpis.append(kp);}left.append(kpis);
    const legend=E('div','oleg');legend.style.marginTop='calc(4*var(--u))';legend.append(E('span','f12 b7',`检查 ${cc.configured||0} 项：`));for(const[state,cls,label]of[['fail','f','有未通过'],['incomplete','i','有未完成'],['pass','ok','已通过'],['unsupported','u','平台暂不支持'],['absent','','无对应结构']])legend.append(append(E('span',state==='absent'?'i3':''),cls?E('i',cls):null,document.createTextNode(label+' '),E('b','',sc[state]||0)));if(sc.not_applicable)legend.append(append(E('span','i3'),E('i','na'),document.createTextNode('本次不适用 '),E('b','',sc.not_applicable)));
    if(sc.unconfirmed){
      legend.style.flexWrap='wrap';
      legend.append(append(E('span','i2'),document.createTextNode('无法确认 '),E('b','',sc.unconfirmed)));
    }
    left.append(legend);
    const matrix=E('div','ovwrap'),layer=E('div','ovl');matrix.dataset.view='cat';matrix.append(layer);left.append(matrix);
    // Share column widths across the matrix. Only the checks may wrap.
    const header = text => E('div', 'ovd ovhd vc', text);
    const columns = E('div', 'ovrow');
    append(columns, header('风险类别'), header('检查（每格一项，格内数字为问题数）'),
      header('未通过问题'), header('页码'));
    layer.append(columns);
    const stateOf=b=>b.state||b.status||(b.counts?.fail?'fail':b.counts?.indeterminate?'incomplete':b.counts?.pass?'pass':'unsupported');
    const rank=b=>b.reference_category_number?1:({fail:0,incomplete:2,indeterminate:2,pass:3,not_applicable:4,unsupported:5})[stateOf(b)]??2;
    let longest = 0, width = 28;
    for (const index of rowNumbers) {
      const c = cats[index], checks = arr(c.matrix_checks || c.checks);
      const line = E('div', 'ovrow'), label = E('div', 'ovd ovlab vc');
      label.dataset.categoryNumber = c.number;
      append(label, E('span','idx',num(c.number)), E('span','nm',c.name));
      line.append(label);
      layer.append(line);
      const group = E('div', 'ovchecks');
      checks.forEach((b, i) => {
        if (['absent','no_structure'].includes(b.state || b.status)) return;
        const cl = b.reference_category_number ? 'r' :
          ({fail:'f',incomplete:'i',indeterminate:'i',pass:'ok',unsupported:'u',not_applicable:'na'})[stateOf(b)] || 'i';
        const cell = E('i', 'ovc ' + cl);
        cell.dataset.categoryNumber = c.number;
        cell.dataset.checkIndex = i;
        cell.style.order = rank(b);
        cell.title = b.display_name || '';
        cell.dataset.issueNumbers = arr(b.issue_numbers).join(' ');
        if (cl === 'f' || cl === 'r') cell.append(E('b','',b.counts?.fail || arr(b.issue_numbers).length));
        // Keep wide issue counts legible without shifting subsequent columns.
        if (cell.textContent.length > 3) width = Math.max(width, 4 + 9 * cell.textContent.length);
        group.append(cell);
      });
      longest = Math.max(longest, group.childElementCount);
      if (!group.childElementCount) {
        const label=c.unconfirmed_check_count
          ? (c.absent_check_count?'无对应结构 '+c.absent_check_count+' 项 · ':'')+'无法确认 '+c.unconfirmed_check_count+' 项'
          : c.configured_check_count?'无对应结构':'本次规则集未配置检查项';
        line.append(E('span','ovd vc f12 i3',label));
        continue;
      }
      const count = arr(c.issue_numbers).length, n = E('div','ovd vc');
      if (count) append(n,E('span','num b6 f18',count),E('span','f11 i2',' 个'));
      else n.append(E('span','num f16 i3','0'));
      const ref = count ? link('见类别','category',c.number) : E('span','i3','—');
      if (c.reference_page) ref.dataset.displayPage = c.reference_page;
      append(line, group, E('div','ovd vc f11 i3',group.childElementCount+' 项'), n, append(E('div','ovd vc f12'),ref));
    }
    // Reserve 160 of 700 units for the right-hand columns and their gutters.
    // Keep the original 196-unit start where possible, then tighten the gap,
    // leaving at least 120 units for labels. Flex wraps against actual text widths.
    const span = gap => longest * (width + gap) - gap;
    const gap = span(8) <= 412 ? 8 : 4;
    matrix.style.setProperty('--ov-width', width);
    matrix.style.setProperty('--ov-gap', gap);
    matrix.style.setProperty('--ov-label', Math.max(120, Math.min(188, 532 - span(gap))));
    const missing=[...new Set(rowNumbers.flatMap(i=>arr(cats[i].issue_numbers)).filter(n=>['unmarked','unlocated','none'].includes(issueByNumber(n)?.location?.kind)))];const cap=append(E('div','mcap'),E('b','','全部问题的位置'));if(missing.length>12){cap.append(document.createTextNode(` · ${missing.length} 个问题未标出；`),link('见问题详情','issue',missing[0]));}else if(missing.length)cap.append(document.createTextNode(' · 问题 '+missing.map(num).join('、')+' 未标出'));right.append(cap);
    const legend2=E('div','lg');legend2.style.cssText='position:absolute;left:calc(12*var(--u));right:calc(12*var(--u));bottom:calc(12*var(--u));z-index:5;flex-wrap:wrap';append(legend2,append(E('span'),E('span','sw x'),document.createTextNode('准确位置')),append(E('span'),E('span','sw p'),document.createTextNode('所在范围')));
    const ovNote=evidence[ovIdx]?.annotation_note;if(ovNote)legend2.append(E('span','lg-note i2',ovNote));
    right.append(legend2);
    const stage=page('overview','结论与总览','概览',body),grade=R.resource_grade||{},steps=arr(grade.steps),common=[];
    if(!(ec.fail||cc.failed||arr(D.issues).length)&&(sc.incomplete||sc.unsupported||sc.unconfirmed)){
      stage.querySelector('.rh').insertBefore(E('span','f13 b7 i2',
        '尚有检查未完成或覆盖不明，不能据此认定整件合格。'),stage.querySelector('.rh .ctl'));
    }
    if(grade.image_long_edge)common.push(`证据图片降为长边 ${grade.image_long_edge} 像素`);
    if(steps.includes('remove-supplementary-views'))common.push('未收录补充视角图');
    const omit3d=steps.includes('remove-optional-3d');
    if(common.length||omit3d){
      const note=E('span','resource-footer-note f11 i3');note.dataset.resourceNote='true';
      if(!common.length)note.classList.add('screen-only');
      note.append(document.createTextNode('为控制文件体积，'+common.join('，')));
      if(omit3d)note.append(E('span','screen-only',(common.length?'，':'')+'未内嵌三维模型'));
      note.append(document.createTextNode('。'));stage.querySelector('.rf').insertBefore(note,stage.querySelector('.pgn'));
    }
    return stage;
  }

  function categoryContent(c,blocks,other,wide,continued=false,compactOther=false,otherColumn=null){
    if(continued){
      const body=E('div','category-layout category-continued'),col0=E('div','v ckcol g8'),col1=E('div','v ckcol g8');
      for(const b of blocks)(b.col===1?col1:col0).append(checkBlock(b.check||c.checks[b.index],c.number,b.index,b.texts));
      if(other.length)(otherColumn===1?col1:!col0.childElementCount?col0:col1.childElementCount?col1:col0).append(otherChecks(other,compactOther));
      append(body,col0,col1);
      return body;
    }
    const catImgIdx=c.overview_image_index??R.overview_image_index??D.overview_image_index;
    const body=E('div','category-layout'),left=E('div','v g8 category-left'),right=E('div','v f1 ckcol '+(wide?'g12':'g8'));body.style.cssText='display:flex;gap:calc(28*var(--u))';left.style.flex=wide?'0 0 60%':'0 0 36%';append(body,left,right);
    const vis=image(catImgIdx,'本类问题的位置','vis image-box',{inlineLegendNote:true});vis.classList.add('f1');left.append(vis);const legend=E('div','lg');legend.style.flexWrap='wrap';for(const[cl,t]of[['x','准确位置'],['p','所在范围']])legend.append(append(E('span'),E('span','sw '+cl),document.createTextNode(t)));const unknown=[...new Set(arr(c.issue_numbers).filter(n=>['unmarked','unlocated','none'].includes(issueByNumber(n)?.location?.kind)))];if(unknown.length>12)legend.append(append(E('span'),document.createTextNode(`本类 ${unknown.length} 个问题未标出；`),link('见问题详情','issue',unknown[0])));else if(unknown.length)legend.append(E('span','',`问题 ${unknown.map(num).join('、')} 未标出`));
    const catNote=evidence[catImgIdx]?.annotation_note;if(catNote)legend.append(E('span','lg-note i2',catNote));
    left.append(legend);
    for(const b of blocks)right.append(checkBlock(b.check||c.checks[b.index],c.number,b.index,b.texts));const notes=E('div','v g12'+(wide?' mt-a':''));notes.dataset.categoryNotes='true';const ci=cats.findIndex(x=>x.number===c.number);notes.append(interpretation(c.interpretation,true,['categories',ci,'interpretation','text']));if(c.manual_note)append(notes,E('div','b7 f13','本类人工备注'),editable(paragraph(c.manual_note),['categories',ci,'manual_note'],0,c.manual_note.length,'本类人工备注'));else if(ci>=0)notes.append(addEdit(['categories',ci,'manual_note'],'添加本类人工备注'));if(c.suppress_narrative)notes.replaceChildren();(wide?right:left).append(notes);if(other.length)(wide?notes:right).append(otherChecks(other,compactOther));return body;
  }

  function splitCheck(source, index, measureFragment, overrideTexts=null) {
    const base = { ...source },
      texts = [],
      dist = { ...(source.distribution || {}) },
      rowKey = ["rows", "tiers", "conditions"].find((k) => arr(dist[k]).length),
      rows = rowKey ? arr(dist[rowKey]) : [];
    // Only over-page blocks use this flow. Short identity/context stays repeated;
    // long engineering text remains complete in the measured text continuation.
    for (const [key, label, limit] of [
      ["context", "适用条件", 100],
      ["requirement", "要求", 100],
    ])
      if ((base[key] || "").length > limit) {
        texts.push({ label, text: base[key] });
        base[key] = "";
      }
    if ((dist.text || "").length > 140) {
      texts.push({ label: "判定说明", text: dist.text });
      dist.text = "";
    }
    texts.push(
      {
        label: "规则说明",
        text: source.rule_explanation || "规则库未提供说明",
      },
      { label: "规则建议", text: source.rule_advice || "" },
    );
    if(overrideTexts)texts.splice(0,texts.length,...overrideTexts);
    if (rowKey) dist[rowKey] = [];
    base.distribution = dist;
    let currentRows = [],
      currentTexts = [],
      out = [];
    const descriptor = (rs = currentRows, ts = currentTexts) => ({
      index,
      check: {
        ...base,
        continues_on_next_page: true,
        distribution: rowKey ? { ...dist, [rowKey]: rs } : dist,
      },
      texts: ts,
    });
    const fits = (rs, ts) => measureFragment(descriptor(rs, ts), out.length === 0) <= BODY - 12;
    const flush = () => {
      out.push(descriptor());
      currentRows = [];
      currentTexts = [];
    };
    for (const original of rows) {
      if (fits([...currentRows, original], currentTexts)) {
        currentRows.push(original);
        continue;
      }
      if (currentRows.length || currentTexts.length) flush();
      if (fits([original], [])) {
        currentRows.push(original);
        continue;
      }
      const row = { ...original };
      for (const key of ["label", "text", "measured_text", "requirement_text"])
        if ((row[key] || "").length > 60) {
          texts.unshift({ label: "判定说明", text: row[key] });
          row[key] = "";
        }
      currentRows.push(row);
    }
    for (const t of texts) {
      let rest = t.text || "";
      while (rest) {
        const [part, left] = fittingPrefix(rest, (text) =>
          fits(currentRows, [...currentTexts, { label: t.label, text }]),
        );
        if (!part) {
          if (!currentRows.length && !currentTexts.length) throw Error("检查块无法容纳正文");
          flush();
          continue;
        }
        currentTexts.push({ label: t.label, text: part });
        rest = left;
        if (rest) flush();
      }
    }
    if (currentRows.length || currentTexts.length || !out.length) flush();
    out[out.length-1].check.continues_on_next_page=false;
    warnings.push("单个检查块超过整页，判定图、条件和规则文字已完整续页。");
    return out;
  }
  function measureCategoryLayout(c, blocks, other, wide, compactOther=false) {
    // Use final selectors. Count only child heights and the gap, excluding intentional auto margins.
    const body = categoryContent(c, blocks, other, wide, false, compactOther),
      stage = page("category", c.name, "风险类别 " + num(c.number), body,
        { category: c, wide }),
      columns = [...body.children],
      previousTheme = document.documentElement.dataset.theme,
      themes = [];
    for (const column of columns)
      for (const child of column.children) child.style.flexShrink = "0";
    measure.append(stage);
    try {
      for (const theme of ["light", "dark"]) {
        document.documentElement.dataset.theme = theme;
        syncCharts(body);
        const available = body.getBoundingClientRect().height;
        const heights = columns.map((column) => {
          const children = [...column.children].filter((child) =>
            getComputedStyle(child).display !== "none");
          const gap = parseFloat(getComputedStyle(column).rowGap) || 0;
          return children.reduce((height, child) =>
            height + child.getBoundingClientRect().height, 0) +
            Math.max(0, children.length - 1) * gap;
        });
        const horizontalOverflow = columns.map((column) => {
          const bounds = column.getBoundingClientRect(),
            walker = document.createTreeWalker(column, NodeFilter.SHOW_TEXT),
            range = document.createRange();
          let overflow = 0, node;
          while ((node = walker.nextNode())) {
            if (!node.textContent.trim() || node.parentElement.closest("svg")) continue;
            range.selectNodeContents(node);
            for (const rect of range.getClientRects())
              overflow = Math.max(overflow, bounds.left - rect.left, rect.right - bounds.right);
          }
          return overflow;
        });
        themes.push({
          theme,
          available_height: available,
          left_content_height: heights[0],
          right_content_height: heights[1],
          right_fill_ratio: heights[1] / available,
          horizontal_overflow: Math.max(...horizontalOverflow),
          // scrollHeight rounds to integer pixels, so allow only its rounding.
          // Do not use column.scrollWidth: check backgrounds intentionally bleed
          // 12px outside the column. Text must remain inside its content bounds.
          fits: available > 0 && heights.every((height) => height <= available + 0.01) &&
            columns.every((column) => column.scrollHeight <= column.clientHeight + 1) &&
            horizontalOverflow.every((overflow) => overflow <= 0.5),
        });
      }
    } finally {
      if (previousTheme === undefined) delete document.documentElement.dataset.theme;
      else document.documentElement.dataset.theme = previousTheme;
      stage.remove();
    }
    return {
      layout: wide ? "wide" : "standard",
      right_fill_ratio: Math.max(...themes.map((value) => value.right_fill_ratio)),
      fits: themes.every((value) => value.fits),
      themes,
    };
  }

  function narrativeContinuation(c,index,kind,text,start) {
    const body=E('div','v g16 narrative-continuation'),label=kind==='interpretation'?'本类解读（续）':'本类人工备注（续）';body.style.gap='calc(16*var(--u))';
    body.append(E('div','b7 f15',label));
    if(kind==='interpretation')body.append(E('span','tag',c.interpretation.provenance||'AI 生成 · 未经工程确认'));
    const path=kind==='interpretation'?['categories',index,'interpretation','text']:['categories',index,'manual_note'];
    body.append(editable(paragraph(text),path,start,start+text.length,label));return body;
  }
  function categoryPages(source, index) {
    // Long editable prose follows the same measured typography. Its complete
    // text lives in D; descriptors hold only display fragments and offsets.
    const c={...source,interpretation:{...source.interpretation,text:''},manual_note:''},extra=[];
    for(const kind of ['interpretation','manual_note']){
      const text=kind==='interpretation'?source.interpretation?.text||'':source.manual_note||'';
      if(!text)continue;
      const [first,remaining]=fittingPrefix(text,t=>{
        if(kind==='interpretation')c.interpretation.text=t;else c.manual_note=t;
        return measureElement(categoryContent(c,[],[],false),WIDTH)<=BODY-4;
      });
      if(kind==='interpretation')c.interpretation.text=first;else c.manual_note=first;
      let rest=remaining,start=first.length;
      while(rest){const [fragment,left]=fittingPrefix(rest,t=>measureElement(narrativeContinuation(source,index,kind,t,start),900)<=BODY);
        if(!fragment)throw Error('解读文字无法分页');
        extra.push({kind:'category-narrative',category:index,field:kind,text:fragment,start});start+=fragment.length;rest=left;
      }
    }
    categoryNarratives.set(index,c);
    const blocks = arr(c.checks).map((_, index) => ({ index })),
      other = arr(c.other_checks),
      out = [];
    // Spec Rev-7 §3.3: Page 1 uses standard 36%/64% layout until right column fills.
    // Continuation pages drop the whole-part image and narrative, packing check blocks
    // across TWO equal columns with "（续）" in the page header.
    const colWidth = (WIDTH - 28) / 2;
    // Measure the real grid, including the narrower chart and reference columns.
    const measureCol = (items, other = [], compact = false) =>
      measureElement(categoryContent(c, items, other, false, true, compact, items[0]?.col), WIDTH);
    const measureContinuation = block => measureCol([block]);
    const firstBlocks = [];
    let spilled = [];
    for (let bi = 0; bi < blocks.length; bi++) {
      const b = blocks[bi];
      const blockEl = checkBlock(c.checks[b.index], c.number, b.index);
      const bh = measureElement(blockEl, WIDTH * 0.64 - 32);
      if (bh > BODY) {
        if (firstBlocks.length) {
          spilled = blocks.slice(bi);
          break;
        }
        // Only the first fragment gets the model-page column. Fit all remaining
        // rows and text directly in the two-column grid, before consuming them.
        const frags = splitCheck(c.checks[b.index], b.index, (part, first) => first
          ? measureElement(checkBlock(part.check, c.number, part.index, part.texts), WIDTH * 0.64 - 32)
          : measureContinuation(part));
        firstBlocks.push(frags[0]);
        for (const f of frags.slice(1)) spilled.push(f);
        spilled.push(...blocks.slice(bi + 1));
        break;
      }
      const test = [...firstBlocks, b];
      if (measureElement(categoryContent(c, test, [], false, false), WIDTH) <= BODY) {
        firstBlocks.push(b);
      } else {
        if (!firstBlocks.length) {
          firstBlocks.push(b);
          spilled = blocks.slice(bi + 1);
        } else {
          spilled = blocks.slice(bi);
        }
        break;
      }
    }
    out.push({
      kind: "category",
      category: index,
      blocks: firstBlocks,
      other: [],
      wide: false,
      continued: false,
    });
    // Pack any spilled blocks into 2-column continuation pages.
    if (spilled.length) {
      const expanded = [];
      for (const b of spilled) {
        if (b.check) { expanded.push(b); continue; }
        const bh = measureContinuation(b);
        if (bh > BODY) {
          expanded.push(...splitCheck(c.checks[b.index], b.index, measureContinuation));
        } else {
          expanded.push(b);
        }
      }
      let curCol = 0, col0 = [], col1 = [];
      const flushCont = () => {
        out.push({
          kind: "category",
          category: index,
          blocks: [...col0.map(b => ({ ...b, col: 0 })), ...col1.map(b => ({ ...b, col: 1 }))],
          other: [],
          wide: false,
          continued: true,
        });
        col0 = []; col1 = []; curCol = 0;
      };
      for (const b of expanded) {
        const column = curCol === 0 ? col0 : col1;
        if (measureCol([...column, b]) <= BODY) {
          column.push(b);
          continue;
        }
        if (!column.length || measureContinuation(b) > BODY) throw Error("检查块超出续页栏高");
        if (curCol === 0) {
          curCol = 1;
          col1.push(b);
        } else {
          flushCont();
          col0.push(b);
        }
      }
      if (col0.length || col1.length) flushCont();
    }
    let last = out[out.length - 1];
    const fitsOtherOnLast = (otherList,compactOther=false) => {
      // Check for a single line even if two short lines fit the height.
      if(compactOther&&measureElement(otherChecks(otherList,true),last.continued?colWidth:WIDTH*.64-28)>27)return false;
      if (!last.continued) {
        return measureCategoryLayout(c,last.blocks,otherList,false,compactOther).fits;
      }
      const c0 = last.blocks.filter(b => b.col !== 1), c1 = last.blocks.filter(b => b.col === 1);
      const target = (c1.length || !c0.length) ? c1 : c0;
      return measureCol(target, otherList,compactOther) <= BODY;
    };
    const pushNewCont = () => {
      last = { kind: "category", category: index, blocks: [], other: [], wide: false, continued: true };
      out.push(last);
    };
    // Avoid a continuation just for the secondary coverage summary.
    if(other.length&&!fitsOtherOnLast(other)){
      if(fitsOtherOnLast(other,true)){
        last.other=other;last.compact_other=true;
      }else{
        const moved=last.blocks.pop();
        if(moved){
          if(last.continued&&!last.blocks.length)out.pop();
          pushNewCont();
          const fragments=measureContinuation(moved)<=BODY?[moved]:splitCheck(moved.check||c.checks[moved.index],moved.index,measureContinuation,moved.texts);
          for(const fragment of fragments){
            if(last.blocks.length&&measureCol([...last.blocks,fragment])>BODY)pushNewCont();
            last.blocks.push({...fragment,col:0});
          }
        }
        last.other=other;last.compact_other=true;
        if(measureCol(last.blocks,other,true)>BODY)last.other_column=1;
      }
    }else if(pairedCoverageCounts(other)){
      // Measure the two counts together to avoid spurious continuations.
      last.other=other;
    }else for (const item of other) {
      if (item.state !== 'absent' && arr(item.checks).length > 1 && measureCol([], [item]) > BODY) {
        let chunk = [], start = 0;
        const part = (checks, end) => ({ ...item, checks, check_range: [start + 1, end] });
        for (let i = 0; i < item.checks.length; i++) {
          const candidate = [...chunk, item.checks[i]];
          if (!fitsOtherOnLast([...last.other, part(candidate, i + 1)]) && (chunk.length || last.other.length || last.blocks.length)) {
            if (chunk.length) last.other.push(part(chunk, i));
            pushNewCont();
            chunk = [];
            start = i;
          }
          chunk.push(item.checks[i]);
        }
        if (chunk.length) last.other.push(part(chunk, item.checks.length));
        continue;
      }
      if (!fitsOtherOnLast([...last.other, item]) && (last.other.length || last.blocks.length)) {
        pushNewCont();
      }
      last.other.push(item);
    }
    if (out.length === 1) {
      const only = out[0],
        standard = measureCategoryLayout(c, only.blocks, only.other, false,only.compact_other),
        intact = only.blocks.length === blocks.length &&
          only.blocks.every((block) => !block.check && !block.texts),
        limit = blocks.length === 1 ? 0.5 : blocks.length === 2 ? 0.7 : null;
      let wide = intact && limit !== null && (blocks.length === 1 || standard.right_fill_ratio < limit)
          ? measureCategoryLayout(c, only.blocks, only.other, true,only.compact_other) : null;
      // Keep a wide model if one full check and a one-line summary fit.
      if (wide && !wide.fits && blocks.length === 1 && only.other.length && !only.compact_other &&
          measureElement(otherChecks(only.other,true),WIDTH*.4-28)<=27) {
        const compactWide = measureCategoryLayout(c,only.blocks,only.other,true,true);
        if (compactWide.fits) { wide=compactWide;only.compact_other=true; }
      }
      // The two-check exception requires a complete page below 70% fill.
      only.wide = Boolean(wide?.fits)&&(!only.compact_other||measureElement(otherChecks(only.other,true),WIDTH*.4-28)<=27);
      only.layout_selection = {
        rule: only.wide
          ? blocks.length === 1 ? "single-check-fits-wide" : "two-short-checks-below-seventy"
          : "standard",
        standard,
        wide,
      };
    }
    out.forEach((descriptor,i)=>{
      descriptor.narrative=i?{interpretation:{},manual_note:'',suppress_narrative:true}:{interpretation:c.interpretation,manual_note:c.manual_note};
      // The next block may be in the other column on the very same page.
      // Only the last piece on a page can promise a link to a later page.
      descriptor.blocks.forEach((block,j)=>{
        if (block.check && descriptor.blocks[j+1]?.index === block.index) block.check.continues_on_next_page = false;
      });
    });
    return out.concat(extra);
  }
  function gapTable(rows){const table=E('table','tbl gap-table'),cols=E('colgroup'),thead=E('thead'),h=E('tr');[11,21,18,30,20].forEach(width=>{const col=E('col');col.style.width=width+'%';cols.append(col);});table.append(cols);['类型','检查','部位','原因','下一步'].forEach(t=>h.append(E('th','',t)));thead.append(h);table.append(thead);const body=E('tbody');rows.forEach(r=>{const tr=E('tr');if(r.number!==undefined)tr.dataset.gapGroup=r.number;tr.append(append(E('td'),E('span','st ind',r.kind_label||labelState(r.status))));[r.check_name,r.part_name||'整件',r.reason,r.next_step].forEach(t=>tr.append(E('td','',t||'—')));body.append(tr);});table.append(body);return table;}

  function gapContent(rows=[],unsupported=[],na=[],meta={}){
    if(meta.continued){const body=E('div','v g12 gap-continuation');append(body,E('div','f15 b7','本次需要处理的事项（续）'),gapTable(rows));return body;}
    const body=E('div','flow-columns gap-first'),left=E('div','v g12 gap-pending'),right=E('div','v g12 gap-coverage');body.style.gap='calc(36*var(--u))';left.style.flex='1.5';right.style.flex='1';append(body,left,right);
    // Count the entire report. Infer totals from all gap pages for fixtures without engineering input.
    const fixturePages=arr(supplied?.pages).filter(p=>p.kind==='gaps'),
      total=(key,items)=>fixturePages.length?fixturePages.reduce((n,p)=>n+arr(p[key]).length,0):items.length,
      pendingCount=meta.pending_count??total('rows',rows),
      unsupportedCount=meta.unsupported_count??total('unsupported',unsupported),
      naCount=meta.na_count??total('na',na);
    const heading=(text,count,suffix='项')=>append(E('div','h jb ab'),E('span','f15 b7',text),append(E('span','f12 i2'),E('span','num b6',count),document.createTextNode(' '+suffix)));
    append(left,heading('本次需要处理的事项',pendingCount),rows.length?gapTable(rows):pendingCount?link('待处理事项续见下一页','gap-next','first'):paragraph('本次没有需要处理的未完成事项','i2'),paragraph(D.coverage_statement||'本报告只覆盖已识别的结构；结构识别是否完整未经证明。','panel f12 i2 mt-a'));
    append(right,heading('平台暂不支持的检查',unsupportedCount));if(unsupported.length){const description=E('div','f11 i3',meta.unsupported_description||'已配置在规则集中，当前版本还不能自动计算。');description.style.lineHeight='1.65';right.append(description);
      const names=g=>arr(g.check_names).length?g.check_names:[g.check_name],groups=meta.unsupported_groups||cats.map(c=>({category_number:c.number,category_name:c.name.replace(/风险$/,''),check_names:[...new Set(unsupported.filter(g=>arr(g.category_numbers).includes(c.number)).flatMap(names))]})).filter(g=>g.check_names.length);if(!groups.length)groups.push({category_name:'未分类',check_names:[...new Set(unsupported.flatMap(names))]});
      const table=E('table','tbl f12');for(const g of groups){const name=E('td');name.style.whiteSpace='nowrap';if(g.category_number)name.append(E('span','idx',num(g.category_number)));append(name,document.createTextNode(g.category_name+' '),E('span','num i3',g.count??g.check_names.length));table.append(append(E('tr'),name,E('td','i2',g.check_names.join('、'))));}right.append(table);
    }else if(!unsupportedCount)right.append(paragraph('本次没有平台暂不支持的检查','f12 i2'));
    const naBox=E('div','v g4');naBox.style.marginTop='calc(4*var(--u))';append(naBox,heading('本次不适用',naCount,'次判定'),E('div','f12 i2',meta.na_text||na.map(r=>`${r.check_name}${r.part_name?'（'+r.part_name+'）':''}：${r.reason}`).join('\n')||(naCount?'':'本次没有不适用的判定')));right.append(naBox);
    if(meta.coverage_continues)right.append(link('覆盖说明续见第 000 页','coverage-next','first'));return body;
  }

  function coverageContent(unsupported,na,meta){const right=gapContent([],unsupported,na,{...meta,continued:false,coverage_continues:false}).querySelector('.gap-coverage');right.classList.add('coverage-continuation');right.style.flex='none';return right;}

  function flowGapPages() {
    const groups=Array.isArray(D.gap_groups)?D.gap_groups:arr(D.gaps),
      pending=groups.filter(r=>!['unsupported','not_applicable'].includes(r.status)),
      unsupportedGroups=groups.filter(r=>r.status==='unsupported'),
      // A merged row's category union does not assign every check to every
      // category. Keep each fixed check/category pair when laying out coverage.
      // Multiple gap rows can belong to one check. Use the overview's check total.
      unsupported=unsupportedGroups.flatMap(group=>{
        if(!arr(group.check_entries).length)return[group];
        const {check_names,check_entries,...shared}=group;
        return check_entries.map(entry=>({...shared,check_name:entry.check_name,category_numbers:arr(entry.category_numbers)}));
      }),
      na=Array.isArray(D.not_applicable_results)?D.not_applicable_results:groups.filter(r=>r.status==='not_applicable'),
      count=rows=>rows.reduce((n,r)=>n+(r.entry_count??1),0),
      unsupportedCount=D.counts?.checks?.status_counts?.unsupported??count(unsupportedGroups),
      totals={pending_count:count(pending),unsupported_count:unsupportedCount,na_count:D.counts?.evaluations?.not_applicable??count(na)},
      first={kind:'gaps',rows:[],unsupported,na,...totals},result=[],coveragePages=[];
    let current=first;
    const blank=()=>({kind:'gaps',continued:true,rows:[],unsupported:[],na:[],...totals}),
      height=p=>measureElement(gapContent(p.rows,p.unsupported,p.na,p),WIDTH),
      fits=(p,row)=>height({...p,rows:[...p.rows,row]})<=BODY,
      flush=()=>{result.push(current);current=blank();};
    // The right-hand coverage statement is complete on the first page. It is
    // never fragmented among left-table pages or replaced by a vague referral.
    if(height(first)>BODY){
      // A single over-page coverage paragraph cannot physically fit one page.
      // Preserve it in a separate, explicitly linked coverage continuation;
      // ordinary table continuation pages remain full-width tables only.
      first.unsupported=[];first.na=[];first.coverage_continues=true;
      const overflow=[];let full=false;
      for(const [kind,rows]of [['unsupported',unsupported],['na',na]])for(const row of rows){const next={...first,[kind]:[...first[kind],row]};if(!full&&height(next)<=BODY)first[kind].push(row);else{full=true;overflow.push({kind,row});}}
      const fresh=()=>({kind:'coverage-continuation',unsupported:[],na:[],...totals});let p=fresh();
      const fitsCoverage=(kind,row)=>measureElement(coverageContent(kind==='unsupported'?[...p.unsupported,row]:p.unsupported,kind==='na'?[...p.na,row]:p.na,p),WIDTH)<=BODY;
      const flushCoverage=()=>{coveragePages.push(p);p=fresh();};
      for(const {kind,row}of overflow){
        if(fitsCoverage(kind,row)){p[kind].push(row);continue;}
        if(p.unsupported.length||p.na.length)flushCoverage();
        let rest={...row};const fields=['reason','next_step','check_name','part_name'].filter(k=>['reason','next_step'].includes(k)||Array.from(rest[k]||'').length>80);
        while(fields.some(k=>rest[k])){
          if(fitsCoverage(kind,rest)){p[kind].push(rest);break;}
          let lo=1,hi=Math.max(...fields.map(k=>Array.from(rest[k]||'').length)),best=0;
          while(lo<=hi){const mid=Math.floor((lo+hi)/2),piece={...rest};fields.forEach(k=>piece[k]=Array.from(rest[k]||'').slice(0,mid).join(''));if(fitsCoverage(kind,piece)){best=mid;lo=mid+1;}else hi=mid-1;}
          const piece={...rest};fields.forEach(k=>{const chars=Array.from(rest[k]||'');piece[k]=chars.slice(0,Math.max(1,best)).join('');rest[k]=chars.slice(Math.max(1,best)).join('');});p[kind].push(piece);if(fields.some(k=>rest[k]))flushCoverage();
        }
      }
      if(p.unsupported.length||p.na.length)coveragePages.push(p);
      warnings.push('单条覆盖说明超过整页，已另设覆盖说明续页并标明页码，原文完整保留。');
    }
    for(const original of pending){
      if(fits(current,original)){current.rows.push(original);continue;}
      if(!current.continued||current.rows.length)flush();
      if(fits(current,original)){current.rows.push(original);continue;}
      let rest={...original};
      const fields=['check_name','part_name','reason','next_step'].filter(k=>['reason','next_step'].includes(k)||Array.from(rest[k]||'').length>80);
      while(fields.some(k=>rest[k])){
        if(fits(current,rest)){current.rows.push(rest);break;}
        const lengths=fields.map(k=>Array.from(rest[k]||'').length);
        let lo=1,hi=Math.max(...lengths),best=0;
        while(lo<=hi){const mid=Math.floor((lo+hi)/2),piece={...rest};fields.forEach(k=>piece[k]=Array.from(rest[k]||'').slice(0,mid).join(''));if(fits(current,piece)){best=mid;lo=mid+1;}else hi=mid-1;}
        if(!best&&current.rows.length){flush();continue;}
        best=Math.max(1,best);const piece={...rest};fields.forEach(k=>{const chars=Array.from(rest[k]||'');piece[k]=chars.slice(0,best).join('');rest[k]=chars.slice(best).join('');});current.rows.push(piece);
        if(fields.some(k=>rest[k]))flush();
      }
      warnings.push('单条未完成事项超过整页，已续页并重复表头，原文完整保留。');
    }
    if(current.rows.length||!result.length)result.push(current);
    return result.concat(coveragePages);
  }
  function summaryContent(parts={}){
    const body=E('div','flow-columns'),left=E('div','v g16'),right=E('div','v');body.style.gap='calc(36*var(--u))';left.style.flex='1.1';right.style.flex='1';left.dataset.summaryLeft='true';right.dataset.summaryRight='true';append(body,left,right);const ai=interpretation(parts.ai||D.summary?.ai,false,['summary','ai','text'],parts.ai_start||0);ai.classList.replace('g4','g8');ai.querySelector('.b7').classList.replace('f13','f15');const p=ai.querySelector('p');p.classList.remove('f12');p.style.lineHeight='1.75';left.append(ai);
    if(parts.manual_note){const note=E('div','v g8');append(note,append(E('div','h jb ac'),E('span','f15 b7','人工备注'),E('span','tag',parts.manual_provenance||'人工填写')),editable(paragraph(parts.manual_note,'jz'),['summary','manual_note'],parts.manual_start||0,(parts.manual_start||0)+parts.manual_note.length,'人工备注'));note.querySelector('p').style.lineHeight='1.75';left.append(note);}else if(!D.summary?.manual_note)left.append(addEdit(['summary','manual_note'],'添加人工备注'));
    const references=parts.rule_reference_text||'';if(references)left.append(E('div','f12 i3 mt-a',references));
    const h=append(E('div','h jb ac'),E('span','f15 b7','行动项'),E('span','tag','人工填写'));h.dataset.actionsHeading='true';h.style.marginBottom='calc(4*var(--u))';right.append(h);arr(parts.actions).forEach((item,i)=>{const value=typeof item==='string'?item:item.text,offset=item.edit_start??0;right.append(append(E('div','act'),E('span','o',typeof item==='string'?i+1:item.number),editable(E('span','',value),['summary','actions'],offset,offset+value.length,'行动项')));});if(!arr(parts.actions).length){h.remove();right.append(addEdit(['summary','actions'],'添加行动项'));}else right.append(addEdit(['summary','actions'],'添加行动项'));
    const record=E('div','f11');record.dataset.summaryRecord='true';record.style.cssText='display:grid;grid-template-columns:auto 1fr;gap:calc(4*var(--u)) calc(16*var(--u));margin-top:auto';const recordRows=[['报告号',R.public_id],['规则集',R.ruleset_label],['分析日期',R.analysis_date]];if(R.local_revision)recordRows.push(['本地修订',`${R.local_revision}${R.saved_date?'，'+R.saved_date+' 保存':''}；修订号不代表工程批准`]);for(const[label,value]of recordRows)append(record,E('span','i3',label),E('span','i2',value));right.append(record);return body;
  }

  function summaryPages() {
    const source = D.summary || {},
      blank = () => ({
        ai: { ...source.ai, text: "" },
        manual_note: "",
        actions: [],
      }),
      result = [];
    let current = blank();
    const flush = () => {
      result.push({ kind: "summary", content: current });
      current = blank();
    };
    for (const kind of ["ai", "manual_note"]) {
      let rest =
        kind === "ai" ? source.ai?.text || "" : source.manual_note || "";
      let offset=0;
      while (rest) {
        const fill = (text) =>
          kind === "ai"
            ? { ...current, ai: { ...current.ai, text }, ai_start:offset }
            : { ...current, manual_note: text, manual_start:offset };
        const [part, left] = fittingPrefix(
          rest,
          (t) => measureElement(summaryContent(fill(t)), WIDTH) <= BODY,
        );
        if (!part) {
          flush();
          continue;
        }
        current = fill(part);
        offset+=part.length;
        rest = left;
        if (rest) flush();
      }
    }
    let actionOffset=0;
    arr(source.actions).forEach((item, i) => {
      let rest = typeof item === "string" ? item : item.text || "";
      while (rest) {
        const fill = (text) => ({
          ...current,
          actions: [...current.actions, { number: i + 1, text, edit_start:actionOffset }],
        });
        const [part, left] = fittingPrefix(
          rest,
          (t) => measureElement(summaryContent(fill(t)), WIDTH) <= BODY,
        );
        if (!part) {
          flush();
          continue;
        }
        current = fill(part);
        actionOffset+=part.length;
        rest = left;
        if (rest) flush();
      }
      actionOffset+=1;
    });
    result.push({ kind: "summary", content: current });
    return result;
  }
  function miniChart(row,viewport=96){
    const m=row.chart,a=row.axis||m?.axis||{},thresholds=arr(row.threshold_labels||m?.thresholds).map(t=>typeof t==='number'?{value:t}:t),actual=finite(row.actual)?row.actual:m?.points?.[0]?.value;
    const interval=row.operator==='between'&&finite(row.expected?.lower)&&finite(row.expected?.upper)?row.expected:
      m?.operator==='between'&&finite(m.bands?.[0]?.from)&&finite(m.bands?.[0]?.to)?{lower:m.bands[0].from,upper:m.bands[0].to}:null;
    const expected=interval?interval.lower:finite(row.expected)?row.expected:thresholds[0]?.value;
    if(!finite(actual)||!finite(expected))return E('span','i3 f11','—');
    const extent=interval?Math.max(actual,interval.upper)-Math.min(actual,interval.lower):0,pad=interval?(extent||Math.max(Math.abs(actual),1))*.1:0;
    const min=finite(a.min)?a.min:interval?Math.min(actual,interval.lower)-pad:Math.min(0,actual,expected),max=finite(a.max)?a.max:interval?Math.max(actual,interval.upper)+pad:Math.max(actual,expected,1)*1.3;
    const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');svg.setAttribute('viewBox',`0 0 ${viewport} 32`);svg.style.cssText='width:100%;display:block';const at=n=>4+(n-min)/(max-min||1)*(viewport-8);
    const add=(tag,attrs,text,parent=svg)=>{const n=document.createElementNS(ns,tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,v));if(text!==undefined)n.textContent=text;parent.append(n);return n;};
    const greater=['>','>=','gt','gte','ge'].includes(row.operator),band=interval?{from:interval.lower,to:interval.upper}:m?.bands?.[0],from=band?(band.from??min):(greater?expected:min),to=band?(band.to??max):(greater?max:expected);
    const defs=add('defs',{}),id='mini-'+Math.random().toString(36).slice(2),gradient=add('linearGradient',{id,x1:0,x2:1},undefined,defs);
    for(const[offset,opacity]of greater?[[0,1],[.7,1],[1,0]]:[[0,0],[.3,1],[1,1]])add('stop',{offset,'stop-color':'#c5d4e8','stop-opacity':opacity},undefined,gradient);
    add('rect',{x:4,y:12,width:viewport-8,height:4,rx:2,fill:'#e6eaef'});
    add('rect',{x:at(from),y:9,width:Math.max(0,at(to)-at(from)),height:10,rx:2.5,fill:interval?'#c5d4e8':`url(#${id})`});
    if(interval){
      svg.dataset.rangeLower=interval.lower;svg.dataset.rangeUpper=interval.upper;
      const bounds=[interval.lower,interval.upper],sameRounded=Number(bounds[0].toFixed(3))===Number(bounds[1].toFixed(3))&&bounds[0]!==bounds[1];
      for(const value of [...new Set(bounds)]){const x=at(value),decimals=row.display_decimals??a.display_decimals,label=thresholds.find(t=>t.value===value)?.label??(sameRounded||value!==0&&Number(value.toFixed(3))===0?value.toExponential(2):decimals!==undefined?value.toFixed(decimals):String(Number(value.toFixed(3))));
        add('line',{x1:x,y1:8,x2:x,y2:20,stroke:'#8fa6c6','stroke-width':1});
        add('text',{x,y:31,'font-size':11,fill:'#8b95a1','text-anchor':x<16?'start':x>viewport-16?'end':'middle','font-family':'Barlow'},label+(row.unit==='°'?'°':''));
      }
    }else add('text',{x:at(expected),y:31,'font-size':11,fill:'#8b95a1','text-anchor':'middle','font-family':'Barlow'},thresholds[0]?.label||((row.display_decimals??a.display_decimals)!==undefined?expected.toFixed(row.display_decimals??a.display_decimals):String(Number(expected.toFixed(3))))+(row.unit==='°'?'°':''));
    add('line',{x1:at(actual),y1:4,x2:at(actual),y2:23,stroke:'#17202a','stroke-width':2.2});return svg;
  }
  function tierStrip(model) {
    const tiers=arr(model.tiers||model.items),ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');svg.setAttribute('viewBox','0 0 349 36');svg.style.cssText='width:100%;display:block';
    const add=(tag,attrs,text)=>{const n=document.createElementNS(ns,tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,v));if(text!==undefined)n.textContent=text;svg.append(n);return n;};
    const numerical=tiers.every(t=>finite(t.min)&&finite(t.max)),low=numerical?Math.min(...tiers.map(t=>t.min)):0,high=numerical?Math.max(...tiers.map(t=>t.max)):tiers.length,range=high-low||1;
    tiers.forEach((t,i)=>{const a=numerical?(t.min-low)/range:tiers.length===2?(i?3/7:0):i/tiers.length,b=numerical?(t.max-low)/range:tiers.length===2?(i?1:3/7):(i+1)/tiers.length,x=1+347*a,w=347*(b-a)-2;const attrs={x,y:16.5,width:w,height:19,rx:4.5,fill:t.selected?'#e3ebf5':'#f2f4f6'};if(t.selected){attrs.stroke='#8fa6c6';attrs['stroke-width']=1.2;}add('rect',attrs);add('text',{x:x+w/2,y:30,'font-size':11,fill:t.selected?'#17202a':'#8b95a1','font-weight':t.selected?600:400,'text-anchor':'middle','font-family':'Microsoft YaHei UI'},t.label||'');if(t.selected){const px=numerical&&finite(model.selected_value)?1+347*(model.selected_value-low)/range:x+w/2;add('path',{d:`M${px-4.5} 10.5 L${px+4.5} 10.5 L${px} 15 Z`,fill:'#17202a'});add('text',{x:px,y:8.5,'font-size':11,'font-weight':600,fill:'#17202a','text-anchor':'middle','font-family':'Barlow'},model.selected_text||model.label||'');}});return svg;
  }
  function gallery(p) {
    const stage=E('section','stage'),rp=E('div','rp gal');stage.dataset.pageKind='gallery';stage.append(rp);
    const headings=E('div','gr gth');['形态','问题卡里的刻度条','类别页里的判定分布'].forEach(s=>headings.append(E('div','',s)));rp.append(headings);
    for(const row of arr(p.rows)){const issue={...issueByNumber(row.issue_number),...row.issue_overrides},r=E('div','gr'),description=append(E('div','gl'),E('b','',row.label),E('span','',row.description)),sample=card(issue,{span:1,part:1,total:1,rows:flattenGroups(issue),chart_variant:'gallery'});sample.className='gc';sample.removeAttribute('data-span');sample.querySelector('.card-first-image')?.replaceWith(E('div','empty f11 gimg','局部图（略）'));sample.querySelector('.card-bottom')?.remove();const main=sample.querySelector('.card-main');if(main){main.style.display='contents';}
      const distributions=E('div','gk');distributions.append(countLabel(row.counts));const d=row.distribution;
      if(d?.kind==='range')distributions.append(chart(d,true));else for(const rr of arr(d?.rows||d?.tiers||d?.conditions)){const b=E('div','brow'),label=append(E('div','bl'),E('b','',rr.label||''));if(rr.text)append(label,E('br'),document.createTextNode(rr.text));append(b,label,rr.chart?chart(rr.chart,true):E('div','f11 i2',rr.state?labelState(rr.state):''));distributions.append(b);}
      append(r,description,sample,distributions);rp.append(r);
    }if(p.note){const note=E('div','f11 i3',p.note);note.style.marginTop='calc(8*var(--u))';rp.append(note);}return stage;
  }
  function screenToolbar(p) {
    const stage=E('section','stage'),rp=E('div','rp screen'),bar=E('div','appbar');stage.dataset.pageKind='screen-toolbar';stage.append(rp);
    const identity=append(E('div','v'),E('span','b7 f13 trunc',R.display_name+' · DFM 分析报告'),E('span','f11 i3 num trunc',R.public_id));identity.style.lineHeight='1.35';bar.append(identity);
    const spacer=()=>{const s=E('span');s.style.flex='1';return s;};append(bar,spacer(),E('span','btn ghost','目录 ▾'),E('span','btn','‹'),E('span','f12',`${p.page_number||3} / ${p.total_pages||14}`),E('span','btn','›'),E('span','btn ghost','跳到问题号'),spacer());
    if(p.unsaved){const n=E('span','f11','● 有未保存的修改');n.style.color='var(--accent)';bar.append(n);}append(bar,append(E('span','seg'),E('span','on','白色'),E('span','','黑色')),E('span','btn','卡片环'),E('span','btn','三维查看'),E('span','btn','另存 HTML'),E('span','btn pri','导出 PDF'));rp.append(bar);
    if(p.file_size_label){const dismiss=E('span','btn','知道了');dismiss.style.cssText='background:transparent;box-shadow:inset 0 0 0 1px #d9c48a;color:#5c4813';rp.append(append(E('div','banner'),E('span','',`文件约 ${p.file_size_label}，打开、翻页和导出 PDF 可能较慢。`),dismiss));}
    const main=E('div');main.style.cssText='flex:1;display:flex;align-items:flex-start;justify-content:center;padding:calc(20*var(--u)) 0;overflow:hidden';const preview=E('div');preview.style.cssText='width:70%;aspect-ratio:16/9;background:#fff;border-radius:var(--r-inner);box-shadow:0 10px 30px rgba(16,24,40,.12);padding:calc(24*var(--u)) calc(36*var(--u));display:flex;flex-direction:column;gap:calc(8*var(--u))';const c=cats[p.category||0];append(preview,E('div','eb','风险类别 '+num(c.number)),E('div','b7 f20',c.name));const row=E('div','h g20 f1'),model=image(p.image_index,'模型视图');model.style.flex='1';const lines=E('div','v g8');lines.style.flex='1.2';for(const w of [90,75,82,60]){const l=E('div');l.style.cssText=`height:calc(8*var(--u));background:var(--hair);border-radius:4px;width:${w}%`;lines.append(l);}append(row,model,lines);preview.append(row);main.append(preview);rp.append(main);return stage;
  }
  function screenViewer(p) {
    const stage=E('section','stage'),rp=E('div','rp screen');stage.dataset.pageKind='screen-viewer';stage.append(rp);rp.style.cssText='background:rgba(23,32,42,.42);padding:calc(24*var(--u))';
    const window=E('div');window.style.cssText='flex:1;background:#fff;border-radius:var(--r-card);display:flex;flex-direction:column;overflow:hidden;position:relative;box-shadow:0 24px 60px rgba(0,0,0,.25)';rp.append(window);
    const bar=E('div','appbar'),seg=E('span','seg');['全部','壁厚','拔模','模具强度','注射成型'].forEach((s,i)=>seg.append(E('span',i===1?'on':'',s)));const lg=E('span','lg');lg.style.marginLeft='calc(4*var(--u))';append(lg,append(E('span'),E('span','sw x'),document.createTextNode('准确位置')),append(E('span'),E('span','sw p'),document.createTextNode('所在范围')));const space=E('span');space.style.flex='1';append(bar,E('span','b7 f14','三维查看'),seg,lg,space,E('span','btn','数值分布 ▾'),E('span','f11 i3','第二步'),E('span','btn','复位'),E('span','btn','标准视图 ▾'),E('span','btn','对准选中'),E('span','f18 i2','✕'));window.append(bar);
    const c=cats[p.category||0],selected=issueByNumber(p.selected_issue),body=E('div');body.style.cssText='flex:1;display:flex;min-height:0';const list=E('div','v');list.style.cssText='width:calc(220*var(--u));box-shadow:1px 0 0 var(--hair);padding:calc(12*var(--u)) 0;font-size:calc(12.5*var(--u))';const heading=E('div','f11 i3',`${c.name} · ${arr(c.issue_numbers).length} 个问题`);heading.style.cssText='padding:0 calc(12*var(--u)) calc(8*var(--u))';list.append(heading);
    for(const n of c.issue_numbers){const issue=issueByNumber(n),on=String(n)===String(p.selected_issue),item=append(E('div','h ac g8'+(on?' li-sel':'')+(issue.location?.kind==='unmarked'?' i3':'')),E('span','pn'+(on?' solid':''),num(n)),E(on?'b':'span','trunc',issue.part_name+(issue.location?.kind==='unmarked'?' · 未标出':'')));item.style.cssText='padding:calc(8*var(--u)) calc(12*var(--u))';list.append(item);}
    const model=image(p.image_index,'模型视图');model.classList.add('viewer-model');model.style.cssText='flex:1;position:relative;background:radial-gradient(110% 100% at 50% 35%,#fbfcfd 0%,#e7ecf1 100%)';if(arr(p.overlap_issue_numbers).length){const pop=E('div','pop');pop.style.cssText='left:57%;top:7%';const title=E('div','f11 i3',`此处有 ${p.overlap_issue_numbers.length} 个问题`);title.style.marginBottom='calc(4*var(--u))';pop.append(title);for(const n of p.overlap_issue_numbers){const issue=issueByNumber(n),r=append(E('div','h ac g8'),E('span','pn'+(n===p.selected_issue?' solid':''),num(n)),document.createTextNode(issue.part_name+' · '+issue.check_name));r.style.padding='calc(4*var(--u)) 0';pop.append(r);}model.append(pop);}
    if(p.field){const field=E('div','f11 i2',`数值分布：${p.field.label} ${p.field.min}`);field.style.cssText='position:absolute;left:calc(16*var(--u));bottom:calc(12*var(--u));background:rgba(255,255,255,.85);border-radius:var(--r-ctl);padding:calc(4*var(--u)) calc(12*var(--u))';append(field,E('span','grad'),E('span','num',`${p.field.max} ${p.field.unit||''}`),document.createTextNode('　颜色表示数值大小，不表示是否合格'));model.append(field);}append(body,list,model);window.append(body);
    const foot=E('div','appbar');foot.style.boxShadow='0 -1px 0 var(--hair)';const identity=append(E('div','v'),E('span','b7 f13',selected.part_name),E('span','f11 i2',selected.check_name));identity.style.lineHeight='1.35';const gap=E('span');gap.style.width='calc(18*var(--u))';const fill=E('span');fill.style.flex='1';append(foot,E('span','pn solid lg2',num(selected.number)),identity,gap,E('span','f12 i2','实测 '+arr(selected.measured).map(m=>m.text).join('；')),E('span','f12 i2','要求 '+selected.requirement_text),locationBadge(selected),fill,E('span','btn pri',`查看详情 · 第 ${p.detail_page||4} 页`));window.append(foot);return stage;
  }
  function createCardBack(issue, cp, cards, pageNumber) {
    const back=E('div','dkb');
      const cat=cats.find(c=>String(c.number)===String(issue.primary_category_number)),loc=locationBadge(issue);loc.classList.add('dkloc');
      const heading=append(E('div','h jb ac'),E('span','dkcat',cat?.name||''),loc),number=E('div','dkn num',num(issue.number));
      if(cp.total>1)number.append(E('span','dkk',cp.part+'/'+cp.total));
      const part=E('div','dkpart',issue.part_name),check=E('div','dkchk',issue.check_name+(cp.continued?'（续）':''));
      const footer=append(E('div','dkpg'),E('span','','问题卡'),E('span','',pageNumber?`第 ${pageNumber} 页`:''));
      // Summarize the planned card, counting repeated fragments once.
      const visibleRows=[...new Map([...arr(cp.rows),...arr(cp.columns).flat()].filter(r=>r.group>=0).map(r=>[r.group+':'+r.row,r])).values()];
      const groups=arr(issue.condition_groups);
      if(cp.span>1&&groups.length){
        back.classList.add('wb');const left=append(E('div','dkl'),heading,number,part,check),right=E('div','dkr');
        const conclusion=groupConclusion(groups);
        append(left,append(E('div','dkcl mt-a'),E('span','k','结论'),E('span','dkcc',conclusion)),footer);
        right.append(E('div','dkm','判定方式：'+groupLogic(issue,groups)));
        const boxes=E('div','dkgs');
        groups.forEach((g,gi)=>{
          const all=arr(g.conditions),rows=visibleRows.filter(r=>r.group===gi);if(!rows.length)return;
          const box=E('div','dkg'),fails=rows.filter(r=>r.state==='fail'),unmet=g.group_unmet_count??all.filter(r=>r.state==='fail').length;
          append(box,E('div','gh',(g.label||`第 ${gi+1} 组`)+(g.logic_text?' · '+g.logic_text:'')),append(E('div','gn'),E('span','num',unmet),document.createTextNode('项未满足')));
          for(const r of fails)box.append(append(E('div','gi'),E('span','',r.label),E('span','num',r.measured_text),E('span','i3','要求 '+r.requirement_text)));
          const omitted=unmet-fails.length;
          if(omitted>0){
            const others=cards.filter(c=>c.issue_number===cp.issue_number&&c.part!==cp.part&&[...arr(c.rows),...arr(c.columns).flat()].some(r=>r.group===gi&&r.state==='fail')).map(c=>c.part);
            box.append(E('div','gx',`另有 ${omitted} 项在${others.length?'第 '+[...new Set(others)].join('、')+' 部分':'其他部分'}`));
          }
          const first=Math.min(...rows.map(r=>r.row))+1,last=Math.max(...rows.map(r=>r.row))+1;
          box.append(E('div','gf',first===1&&last===all.length?`共 ${all.length} 条，全部在本部分`:`本部分第 ${first}–${last} 条，共 ${all.length} 条`));boxes.append(box);
        });right.append(boxes);append(back,left,right);
      }else{
        append(back,heading,number,part,check);const stats=E('div','dkst mt-a');
        if(cp.continued&&visibleRows.length){
          const first=Math.min(...visibleRows.map(r=>r.row))+1,last=Math.max(...visibleRows.map(r=>r.row))+1;
          const groupLabels=[...new Set(visibleRows.map(r=>r.group_label))].join('、');
          append(stats,append(E('div','v'),E('span','k',groupLabels+'（续）'),E('span','vv num',first+'–'+last)),append(E('div','v'),E('span','k','本部分未满足'),E('span','vr num',visibleRows.filter(r=>r.state==='fail').length+' 条')));
        }else append(stats,append(E('div','v'),E('span','k','实测'),E('span','vv num',arr(issue.measured).map(m=>m.text).join('；'))),append(E('div','v'),E('span','k','要求'),E('span','vr num',issue.requirement_text)));
        append(back,stats,footer);
      }
    return back;
  }
  function deck(p) {
    const cards=arr(p.cards),unique=[...new Set(cards.map(c=>c.issue_number))];
    const stage=page('deck','全部 '+unique.length+' 个问题','问题详情 · 卡片环',E('div','dkscene'));
    const rp=stage.querySelector('.rp'),scene=stage.querySelector('.dkscene'),rig=E('div','dkrig');
    rp.classList.add('dkp');scene.classList.remove('bd','report-body');scene.append(rig);
    const active=Math.max(0,Math.min(cards.length-1,p.active_index||0)),selected=cards[active];
    if(selected){
      const issue=issueByNumber(selected.issue_number),controls=E('div','h ac g12 ctl'),current=E('span','f12 i2 trunc');
      current.style.maxWidth='calc(260*var(--u))';
      append(current,E('span','num',`${num(unique.indexOf(issue.number)+1)} / ${num(unique.length)}`),document.createTextNode('　'+issue.part_name+(selected.total>1?' · '+selected.part+'/'+selected.total:'')));
      // Reserve the return slot until cards have spread back into position.
      const back=E('span','btn','卡片环');back.style.opacity='0';back.style.pointerEvents='none';
      append(controls,current,append(E('span','seg'),E('span',p.view==='out'?'':'on','逐张'),E('span',p.view==='out'?'on':'','全览')),back);
      stage.querySelector('.rh').append(controls);
    }
    for(const cp of cards){
      const issue=issueByNumber(cp.issue_number),wrap=E('div','dkc'),front=card(issue,cp),back=createCardBack(issue,cp,cards,cp.page_number||plan?.issue_pages?.[issue.number]||issue.reference_page);
      front.classList.add('dkf');wrap.style.width=`calc(${width(cp.span)}*var(--u))`;
      append(wrap,front,back);rig.append(wrap);
    }
    const bar=append(E('div','dkbar ctl'),E('i'));scene.append(bar);rp._deck={p,rig,bar};return stage;
  }
  function layoutDecks() {
    const smooth=(a,b,value)=>{const t=Math.max(0,Math.min(1,(value-a)/(b-a)));return t*t*(3-2*t);};
    const angle=(w,r)=>2*Math.asin(Math.min(1,w/(2*r)));
    const solve=(f,target,lo)=>{let hi=lo*64;for(let i=0;i<80;i++){const mid=(lo+hi)/2;if(f(mid)>target)lo=mid;else hi=mid;}return hi;};
    for(const rp of host.querySelectorAll('.dkp')){
      const{p,rig,bar}=rp._deck,N=p.cards.length;if(!N)continue;
      const u=rp.clientWidth/1280,W=width(1),H=547,SC=.7,GAP=16,ws=p.cards.map(cp=>width(cp.span)*SC),positions=[0];
      for(let i=1;i<N;i++)positions[i]=positions[i-1]+ws[i-1]/2+GAP+ws[i]/2;
      const closed=N>=14,total=r=>ws.reduce((s,w)=>s+angle(w,r),0)+(closed?N:N-1)*angle(GAP,r),minimum=Math.max(...ws)/2+1;
      let radius;
      if(closed)radius=solve(total,2*Math.PI,minimum);
      else{
        radius=Math.max(solve(r=>14*(angle(W*SC,r)+angle(GAP,r)),2*Math.PI,W*SC/2+1),minimum);
        if(total(radius)>N/14*2*Math.PI)radius=solve(total,N/14*2*Math.PI,minimum);
      }
      const out=p.view==='out',curvature=(out?-1:1)/radius,perspective=Math.round((out?2.16:1.24)*radius);
      const gapAngle=2*Math.asin(GAP*curvature/2),cardAngles=ws.map(w=>2*Math.asin(w*curvature/2)),centers=[0];
      for(let i=1;i<N;i++)centers[i]=centers[i-1]+cardAngles[i-1]/2+gapAngle+cardAngles[i]/2;
      const circumference=centers[N-1]+cardAngles[N-1]/2+gapAngle+cardAngles[0]/2,active=Math.max(0,Math.min(N-1,p.active_index||0)),order=[];
      rig.style.perspective=perspective*u+'px';rig.style.perspectiveOrigin=`${640*u}px ${392*u}px`;rig.style.setProperty('--dkr',16);
      [...rig.children].forEach((wrap,i)=>{
        let a=centers[i]-centers[active];if(closed){const length=Math.abs(circumference);a=((a+length/2)%length+length)%length-length/2;}
        const chord=Math.cos(cardAngles[i]/2),x=Math.sin(a)*chord/curvature,z=(1-Math.cos(a)*chord)/curvature,rotation=((out?Math.PI:0)-a)*180/Math.PI;
        const depth=Math.max(0,-z/(2*radius)),screenX=x*perspective/Math.max(1,perspective-z),half=ws[i]/2*perspective/Math.max(1,perspective-z),hidden=z>perspective-140||Math.abs(screenX)-half>680;
        const opacity=1-(out?.5:0)*smooth(.3,1,depth),w=width(p.cards[i].span);
        wrap.style.transform=`translate3d(${((640+x-w/2)*u).toFixed(2)}px,${((392-H/2)*u).toFixed(2)}px,${(z*u).toFixed(2)}px) rotateY(${rotation.toFixed(2)}deg) scale(.7)`;
        wrap.style.visibility=hidden?'hidden':'';
        // Blur a wide card only when its near edge leaves the reading area.
        const offset=ws[i]/2-W*SC/2;
        let blur=out?Math.max(14*Math.pow(smooth(110+offset,584+offset,Math.abs(screenX)),1.4),14*Math.pow(smooth(.25,.8,depth),1.2)):0;
        blur=Math.round(blur*2)/2;
        for(const face of wrap.children){face.style.opacity=hidden?'0':opacity.toFixed(3);face.style.filter=blur?`blur(${(blur*u).toFixed(1)}px)`:'';}
        order.push([z,i]);
      });
      order.sort((a,b)=>a[0]-b[0]).forEach((entry,rank)=>rig.children[entry[1]].style.zIndex=String(10+rank));
      const thumb=Math.max(1/N,.06),length=closed?positions[N-1]+ws[N-1]/2+GAP+ws[0]/2:positions[N-1];
      bar.firstChild.style.width=thumb*100+'%';bar.firstChild.style.transform=`translateX(${positions[active]/Math.max(1,length)*(240-240*thumb)*u}px)`;
    }
  }

  function buildPlan() {
    const result = { format: "dfm.report-page-plan/v2", pages: [], warnings };
    result.cover = fitCover(cover());
    result.pages.push({ kind: "cover" });
    result.pages.push({ kind: "overview", categories: cats.map((_,i)=>i) });
    cats.forEach((c, ci) => {
      if (!arr(c.issue_numbers).length) return;
      result.pages.push(...categoryPages(c, ci));
      let pageCards = [],
        used = 0;
      const emittedMapEvidence = new Set();
      const flushCards = () => {
        if (pageCards.length) {
          result.pages.push({ kind: "issues", category: ci, cards: pageCards });
          pageCards = [];
          used = 0;
        }
      };
      issues
        .filter(
          (issue) => String(issue.primary_category_number) === String(c.number),
        )
        .forEach((issue) => {
          const ev = Number.isInteger(issue.image_index) ? evidence[issue.image_index] : null;
          if (ev && ev.location_kind === "issue_map") {
            flushCards();
            if (!emittedMapEvidence.has(issue.image_index)) {
              emittedMapEvidence.add(issue.image_index);
              const foundCheckIdx = arr(c.checks).findIndex((ch) => arr(ch.issue_numbers).includes(issue.number));
              const checkIdx = foundCheckIdx >= 0 ? foundCheckIdx : (issue.check_block_index ?? 0);
              result.pages.push({
                kind: "issue-map",
                category: ci,
                check_index: checkIdx,
                evidence_index: issue.image_index,
                issue_numbers: arr(ev.issue_numbers),
              });
            }
            return;
          }
          for (const part of issueParts(issue)) {
            if (used + part.span > 3) flushCards();
            pageCards.push({ issue_number: issue.number, slot: used, ...part });
            used += part.span;
            if (used === 3) flushCards();
          }
        });
      flushCards();
    });
    result.pages.push(...flowGapPages());
    result.pages.push(...summaryPages());
    const supplementary = new Set(
        issues.flatMap((i) => arr(i.supplementary_image_indices)),
      ),
      extra = evidence
        .map((ev, index) => ({ ev, index }))
        .filter((x) => x.ev.appendix || supplementary.has(x.index));
    for (let i = 0; i < extra.length; i += 3)
      result.pages.push({
        kind: "appendix",
        images: extra.slice(i, i + 3).map((x) => x.index),
      });
    result.warnings = [...new Set(warnings)];
    return result;
  }
  function renderPage(p) {
    if(p.kind==='category-narrative'){const c=cats[p.category];return page('category-narrative',c.name+' · 说明（续）','风险类别 '+num(c.number),narrativeContinuation(c,p.category,p.field,p.text,p.start));}
    if(p.kind==='coverage-continuation')return page('coverage-continuation','覆盖说明（续）','覆盖',coverageContent(p.unsupported,p.na,p));
    if (p.kind === 'gallery') return gallery(p);
    if (p.kind === 'screen-toolbar') return screenToolbar(p);
    if (p.kind === 'screen-viewer') return screenViewer(p);
    if (p.kind === 'deck') return deck(p);
    if (p.kind === "cover") {
      const s = cover(),
        n = s.querySelector(".cover-title");
      n.style.fontSize = `calc(${plan.cover.font_size}*var(--u))`;
      n.style.marginTop = `calc(${plan.cover.margin_top}*var(--u))`;
      return s;
    }
    if (p.kind === "overview") return overview(p.categories);
    if (p.kind === "category") {
      const c = cats[p.category];
      const cont = Boolean(p.continued);
      return page(
        "category",
        cont ? c.name + "（续）" : c.name,
        "风险类别 " + num(c.number),
        categoryContent(p.narrative?{...c,...p.narrative}:c, p.blocks, p.other, p.wide, cont,p.compact_other,p.other_column),
        { category: cont ? null : c, wide: p.wide },
      );
    }
    if (p.kind === "issue-map") {
      return window.__renderIssueMapPage(p, plan, D, cats, issues, evidence, host);
    }
    if (p.kind === "issues") {
      const c = cats[p.category],
        grid = E("div", "card-grid");
      for (const cp of p.cards) {
        const item = card(issueByNumber(cp.issue_number), cp);
        item.style.gridColumn = cp.slot + 1 + " / span " + cp.span;
        grid.append(item);
      }
      return page("issues", c.name + " · 问题详情", "风险类别 " + num(c.number) + " · 问题详情", grid);
    }
    if (p.kind === "gaps")
      return page(
        "gaps",
        "未完成与覆盖缺口",
        "覆盖",
        gapContent(p.rows, p.unsupported, p.na, p),
      );
    if (p.kind === "summary")
      return page(
        "summary",
        "综合说明与行动项",
        "总结",
        summaryContent(p.content),
      );
    const grid = E("div", "appendix-grid");
    for (const i of p.images) {
      const ev = evidence[i];
      grid.append(
        (()=>{const col=E('div','v g8'),im=image(i,ev.caption||ev.view_name||'补充视角');im.style.aspectRatio='3/2';const number=arr(ev.issue_numbers)[0],issue=issueByNumber(number),caption=E('span');if(number)caption.append(E('span','pn',num(number)));caption.append(document.createTextNode('　'+(ev.part_name||issue?.part_name||'')+(ev.view_name?' · '+ev.view_name:'')));const ref=number?link('详情','issue',number):E('span','i3',ev.caption||'');if(ev.reference_detail_page)ref.textContent='详情 第 '+ev.reference_detail_page+' 页';else if(number)ref.dataset.issueDetailsPage='1';append(col,im,append(E('div','h jb f12'),caption,ref));return col;})(),
      );
    }
    return page("appendix", "补充证据", "附录", grid);
  }
  function refs() {
    const byCat = new Map(),
      byCheck = new Map(),
      checkPages = new Map(),
      byGap = new Map(),
      byIssue = new Map(),
      issuePageKind = new Map();
    pages.forEach((s, i) => {
      const p = plan.pages[i];
      if (p.kind === "category") {
        const c = cats[p.category];
        if (!byCat.has(String(c.number))) byCat.set(String(c.number), i);
        p.blocks.forEach((b) => {
          const key = c.number + ":" + b.index;
          if (!byCheck.has(key)) byCheck.set(key, i);
          if (!checkPages.has(key)) checkPages.set(key, []);
          checkPages.get(key).push(i);
        });
      }
      if (p.kind === "issues")
        p.cards.forEach((c) => {
          if (!byIssue.has(String(c.issue_number))) {
            byIssue.set(String(c.issue_number), i);
            issuePageKind.set(String(c.issue_number), "issues");
          }
        });
      if (p.kind === "issue-map")
        arr(p.issue_numbers).forEach((n) => {
          if (!byIssue.has(String(n))) {
            byIssue.set(String(n), i);
            issuePageKind.set(String(n), "issue-map");
          }
        });
      if(['gaps','coverage-continuation'].includes(p.kind))for(const row of [...arr(p.rows),...arr(p.unsupported),...arr(p.na)])for(const number of [...(row.number!==undefined?[row.number]:[]),...arr(row.gap_group_numbers)])if(!byGap.has(String(number)))byGap.set(String(number),i);
    });
    const firstGap=plan.pages.findIndex(p=>p.kind==='gaps');
    if(firstGap>=0)for(const group of arr(D.gap_groups))if(group.status==='not_applicable'&&!byGap.has(String(group.number)))byGap.set(String(group.number),firstGap);
    for (const a of host.querySelectorAll("[data-ref-kind]")) {
      if(a.dataset.refKind==='gap-summary'){
        const targets=[...new Set((a.dataset.gapGroups||'').split(' ').map(n=>byGap.get(n)).filter(n=>n!==undefined))].sort((a,b)=>a-b);
        if(!targets.length&&firstGap>=0)targets.push(firstGap);
        if(targets.length){const first=targets[0]+1,last=targets[targets.length-1]+1;a.href='#report-page-'+first;a.textContent='见第\u00a0'+first+(last===first?'':'–'+last)+'\u00a0页';}
        else a.remove();
        continue;
      }
      if(a.dataset.refKind==='coverage-next'){const next=plan.pages.findIndex(p=>p.kind==='coverage-continuation');if(next>=0){a.href='#report-page-'+(next+1);a.textContent='覆盖说明续见第 '+(next+1)+' 页';}continue;}
      if(a.dataset.refKind==='gap-next'){const current=pages.indexOf(a.closest('.stage')),next=plan.pages.findIndex((p,i)=>i>current&&p.kind==='gaps'&&p.rows?.length);if(next>=0){a.href='#report-page-'+(next+1);a.textContent='待处理事项续见第 '+(next+1)+' 页';}continue;}
      if(a.dataset.refKind==='check-next'){
        const current=pages.indexOf(a.closest('.stage'));
        const next=(checkPages.get(a.dataset.refIndex)||[]).find(i=>i>current);
        if(next!==undefined){a.href='#report-page-'+(next+1);a.textContent='本检查续见第\u00a0'+(next+1)+'\u00a0页';}
        continue;
      }
      const map =
        a.dataset.refKind === "category"
          ? byCat
          : a.dataset.refKind === "check"
            ? byCheck
            : a.dataset.refKind==='gap'?byGap:byIssue;
      const target = map.get(a.dataset.refIndex);
      if (target !== undefined) {
        a.href = "#report-page-" + (target + 1);
        if(a.dataset.refKind==='gap')a.textContent='缺口 第\u00a0'+(target+1)+'\u00a0页';
        else if(a.dataset.issueDetailsPage)a.textContent='详情 第\u00a0'+(target+1)+'\u00a0页';
        else if(a.dataset.categoryDetailsPage)a.textContent='判定分布与规则说明见第\u00a0'+(target+1)+'\u00a0页';
        else if (a.dataset.refKind === "check")
          a.textContent = (a.dataset.pageOnly?'第 ':'规则说明 第 ') + (a.dataset.displayPage || target + 1) + " 页";
        else if (a.textContent === "见类别" || a.textContent === "见对应类别")
          a.textContent = "第 " + (a.dataset.displayPage || target + 1) + " 页";
      } else {
        a.removeAttribute("href");
        if(a.dataset.displayPage&&a.dataset.refKind==='check')a.textContent=(a.dataset.pageOnly?'第 ':'规则说明 第 ')+a.dataset.displayPage+' 页';
        else if(a.dataset.displayPage&&a.dataset.refKind==='category')a.textContent='第 '+a.dataset.displayPage+' 页';
      }
    }
    for(const box of host.querySelectorAll('.other-check-refs')){
      const gapLinks=[...box.querySelectorAll('a[data-ref-kind="gap"]')];
      if(gapLinks.length>1){
        const seenPages=new Set();
        const unique=[];
        for(const a of gapLinks){
          const key=a.getAttribute('href')||a.textContent;
          if(!seenPages.has(key)){seenPages.add(key);unique.push(a);}
        }
        if(unique.length<gapLinks.length){
          box.replaceChildren();
          unique.forEach((a,idx)=>{if(idx)box.append(document.createTextNode('、'));box.append(a);});
        }
      }
    }
    for(const label of host.querySelectorAll('[data-card-page-issue]')){
      const issuesStr=label.dataset.cardPageIssues;
      const prefix=label.dataset.morePrefix||'';
      if(issuesStr){
        const keys=issuesStr.split(',');
        const ps=keys.map(k=>byIssue.get(k)).filter(v=>v!==undefined);
        const allMap=keys.length>0&&keys.every(k=>issuePageKind.get(k)==='issue-map');
        const unitLabel=allMap?'定位图':'问题卡';
        if(!ps.length){
          label.textContent='本检查未产生问题卡';
        }else{
          const minP=Math.min(...ps)+1, maxP=Math.max(...ps)+1;
          label.textContent=minP===maxP
            ?(prefix?`${prefix}${unitLabel}第\u00a0${minP}\u00a0页`:`${unitLabel} 第\u00a0${minP}\u00a0页`)
            :`${prefix}${unitLabel}第\u00a0${minP}–${maxP}\u00a0页`;
        }
        label.dataset.pagesResolved='1';
      }else{
        const target=byIssue.get(label.dataset.cardPageIssue);
        const unitLabel=issuePageKind.get(label.dataset.cardPageIssue)==='issue-map'?'定位图':'问题卡';
        label.textContent=target===undefined?'本检查未产生问题卡':(prefix?`${prefix}${unitLabel}第\u00a0${target+1}\u00a0页`:`${unitLabel} 第\u00a0${target+1}\u00a0页`);
      }
    }
    plan.issue_pages = Object.fromEntries(
      [...byIssue].map(([n, p]) => [n, p + 1]),
    );
    plan.category_pages = Object.fromEntries(
      [...byCat].map(([n, p]) => [n, p + 1]),
    );
    plan.gap_group_pages=Object.fromEntries([...byGap].map(([n,p])=>[n,p+1]));
  }
  const imageStats={attempted:0,retried:0,bitmapChecks:0};
  let imageTask, generation=0;
  // Hidden tabs may suspend frames. Bound each yield, not the decode itself.
  const painted=()=>new Promise(done=>{
    const timer=setTimeout(done,250);
    requestAnimationFrame(()=>requestAnimationFrame(()=>{clearTimeout(timer);done();}));
  });
  const printing=window.__DFM_HEADLESS_RENDER__;
  async function decodePages(images, owner) {
    const size=printing?32:8;
    for(let i=0;i<images.length && owner===generation;i+=size){
      // Let the desktop reclaim decoded bitmaps between batches.
      if(i && !printing && images.length>40)await painted();
      if(owner!==generation)return;
      const batch=images.slice(i,i+size);
      imageStats.attempted+=batch.length;
      const results=await Promise.allSettled(batch.map(async img=>img.decode()));
      for(const [j,result] of results.entries()){
        if(result.status==='fulfilled')continue;
        if(owner!==generation)return;
        await painted();
        if(owner!==generation)return;
        const img=batch[j];
        imageStats.retried++;
        try{await img.decode();}
        catch{
          if(owner!==generation)return;
          // A hidden tab may not release compositor bitmaps. Decode the same
          // image independently and immediately release the temporary bitmap.
          imageStats.bitmapChecks++;
          try{(await createImageBitmap(img)).close();}
          catch{
            if(owner!==generation)return;
            const page=pages.indexOf(img.closest('.stage'))+1;
            throw Error('第 '+page+' 页图片无法读取。请重新打开报告，仍有问题请联系报告提供者。');
          }
        }
      }
    }
  }
  function loadImages() {
    const visible=[], rest=[], owner=++generation;
    // Full-document audits do not need a viewport or a paint.
    if(printing)return imageTask=decodePages([...host.querySelectorAll('img')],owner);
    for (const stage of pages) {
      const rect=stage.getBoundingClientRect();
      const target=rect.bottom>0 && rect.top<innerHeight ? visible : rest;
      target.push(...stage.querySelectorAll('img'));
    }
    const first=decodePages(visible,owner);
    imageTask=first.then(async()=>{if(rest.length>40)await painted();await decodePages(rest,owner);});
    imageTask.catch(error=>{if (owner===generation) failed(error);});
    return first;
  }
  async function waitForImages() {
    let current;
    do {
      current=imageTask;
      await current;
    } while (current!==imageTask);
    if (window.reportRuntime.error) throw Error(window.reportRuntime.error);
  }
  function failed(error) {
    const rt=window.reportRuntime;
    rt.ready=rt.interactiveReady=false;
    rt.error=String(error.message||error);
    const notice=document.getElementById('reportNotice');
    if (notice) {
      notice.hidden=false;
      notice.classList.add('level-error');
      document.getElementById('reportNoticeText').textContent=rt.error;
    }
    const status=document.getElementById('readiness');
    if (status) status.textContent=rt.error;
    for (const id of ['print','saveHtml']) {
      const button=document.getElementById(id);
      if (button) button.disabled=true;
      if (button && id==='print') button.textContent='无法导出 PDF';
    }
  }
  // Pagination measures each candidate in both themes. Hide the existing pages
  // for this synchronous pass so those theme switches only lay out the probes.
  function measurePlan(calculate) {
    const style=host.getAttribute('style'), theme=document.documentElement.dataset.theme;
    const spacer=document.createElement('div'), left=host.scrollLeft;
    spacer.style.height=host.getBoundingClientRect().height+'px';
    host.before(spacer);
    host.style.setProperty('display','none','important');
    try { return calculate(); }
    finally {
      if(style===null)host.removeAttribute('style');
      else host.setAttribute('style',style);
      if(theme===undefined)delete document.documentElement.dataset.theme;
      else document.documentElement.dataset.theme=theme;
      spacer.remove();
      if(left)host.scrollLeft=left;
    }
  }
  async function ready(reflow=false,onMounted=null) {
    const previousTheme=document.documentElement.dataset.theme;
    window.reportRuntime.ready=false;
    if(reflow)warnings.length=0;
    await Promise.all([...document.fonts].map((f) => f.load()));
    await document.fonts.ready;
    plan = reflow ? measurePlan(buildPlan) : supplied || buildPlan();
    pages = plan.pages.map(renderPage);
    host.replaceChildren(...pages);
    // Match white after CSSOM normalizes #fff.
    host.querySelectorAll('[style]').forEach(n=>{if(n.style.backgroundColor==='rgb(255, 255, 255)')n.classList.add('white-inline-surface');});
    layoutDecks();
    pages.forEach((p, i) => {
      p.id = "report-page-" + (i + 1);
      const foot = p.querySelector(".pgn");
      if (foot) foot.textContent = plan.pages[i].display_page_number || num(i + 1) + " / " + num(pages.length);
      if (plan.pages[i].scene_id) p.dataset.sceneId = plan.pages[i].scene_id;
    });
    syncCharts(host);
    // Round example heights so following pages start on whole pixels.
    for(const stage of pages)if(['gallery','screen-toolbar','screen-viewer'].includes(stage.dataset.pageKind))stage.style.height=Math.ceil(stage.getBoundingClientRect().height)+'px';
    refs();
    window.reportRuntime.setTheme(previousTheme === 'dark',true);
    if(onMounted)onMounted();
    await loadImages();
    if(reflow)await waitForImages();
    // Rebuild SVG runs after images load to fix blank transformed text in Chromium.
    host.querySelectorAll('.dkp svg text').forEach(n=>{const text=n.textContent;n.textContent='';n.textContent=text;});
    await painted();
    if (window.reportRuntime.error) throw Error(window.reportRuntime.error);
    const headingEl=document.getElementById("reportHeading");
    if(headingEl){const t=R.display_name+" · DFM 分析报告";headingEl.textContent=t;headingEl.title=t;}
    const idEl=document.getElementById("reportPublicId");
    if(idEl){idEl.textContent=R.public_id||"";idEl.title=R.public_id||"";}
    const readyEl=document.getElementById("readiness");
    if(readyEl)readyEl.textContent=pages.length+" 页";
    const totalEl=document.getElementById("totalPages");
    if(totalEl)totalEl.textContent=String(pages.length);
    const printEl=document.getElementById("print");
    if(printEl){printEl.disabled=false;printEl.textContent="导出 PDF";}
    window.reportRuntime.ready = true;
    window.reportRuntime.pagePlan = plan;
    rebuildToolbarNav(pages, plan);
    if(window.reportRuntime.editor)window.reportRuntime.editor.refresh();
    if(window.reportRuntime.cardRing)window.reportRuntime.cardRing.refresh();
    if(window.reportRuntime.viewer)window.reportRuntime.viewer.refresh();
    if(window.reportRuntime.editor?.locked&&printEl){printEl.disabled=true;printEl.textContent="导出 PDF";}
  }

  // Only the editor calls this after flushing all text. Revision metadata
  // participates in cover fitting and summary pagination, never card layout.
  // Reuse a plan only if those measured descriptors still match exactly.
  function refreshRevision() {
    const coverPage=pages[0], column=coverPage?.querySelector('.cover-column');
    if(!column || !plan.cover || !window.reportRuntime.ready || pages.length!==plan.pages.length)return false;
    const revisionCover=cover();
    const summary=plan.pages.filter(p=>p.kind==='summary');
    const matches=measurePlan(()=>JSON.stringify(fitCover(revisionCover))===JSON.stringify(plan.cover)
      && JSON.stringify(summaryPages())===JSON.stringify(summary));
    if(!matches)return false;
    const updates=[];
    for(const [index,stage] of pages.entries()){
      const descriptor=plan.pages[index];
      if(descriptor.kind==='cover')continue;
      const identity=stage.querySelector('.rf > span:first-child');
      if(!identity)return false;
      if(descriptor.kind==='issue-map'){
        // Issue maps use a plain-text suffix, unlike numbered page footers.
        const copy=identity.cloneNode(true);
        const number=copy.querySelector('.num');
        if(!number)return false;
        while(number.nextSibling)number.nextSibling.remove();
        if(R.local_revision)copy.append(document.createTextNode('　本地修订 '+R.local_revision));
        updates.push([identity,copy]);
      }else updates.push([identity,pageIdentity()]);
      if(descriptor.kind==='summary'){
        const old=stage.querySelector('[data-summary-record]');
        const next=summaryContent(descriptor.content).querySelector('[data-summary-record]');
        if(!old||!next)return false;
        updates.push([old,next]);
      }
    }
    const fields=column.querySelector('.cover-fields');
    const next=revisionCover.querySelector('.cover-fields')?.nextElementSibling;
    const previous=fields?.nextElementSibling;
    if(!fields||fields.parentElement!==column||!!R.local_revision!==!!next)return false;
    if(previous&&(!previous.matches('div.f12.i2')||previous.nextElementSibling))return false;
    for(const [old,replacement] of updates){
      normalizeQuantities(replacement);
      old.replaceWith(replacement);
    }
    previous?.remove();
    if(next){normalizeQuantities(next);fields.after(next);}
    return true;
  }

  function scrollToPageNumber(n) {
    const target=document.getElementById("report-page-"+n);
    if(!target)return false;
    const reduced=matchMedia("(prefers-reduced-motion: reduce)").matches;
    target.scrollIntoView({block:"start",behavior:reduced?"instant":"smooth"});
    updateCurrentPage(n);
    return true;
  }
  let trackedPage=1, trackedTotal=1, scrollSyncRaf=0;
  function updateCurrentPage(forcePage) {
    const stages=[...host.querySelectorAll(":scope > .stage")];
    trackedTotal=Math.max(1,stages.length);
    let idx=forcePage;
    if(!Number.isInteger(idx)){
      const barH=document.querySelector(".report-toolbar")?.getBoundingClientRect().height||56;
      const anchor=barH+28;
      let best=1, bestDist=Infinity;
      stages.forEach((s,i)=>{
        const r=s.getBoundingClientRect();
        if(r.bottom<=barH||r.top>=innerHeight)return;
        const dist=Math.abs(r.top-anchor);
        if(dist<bestDist){bestDist=dist;best=i+1;}
      });
      idx=best;
    }
    trackedPage=Math.max(1,Math.min(trackedTotal,idx));
    const curEl=document.getElementById("currentPage"), totEl=document.getElementById("totalPages");
    const prevEl=document.getElementById("prevPage"), nextEl=document.getElementById("nextPage");
    if(curEl)curEl.textContent=String(trackedPage);
    if(totEl)totEl.textContent=String(trackedTotal);
    if(prevEl)prevEl.disabled=trackedPage<=1;
    if(nextEl)nextEl.disabled=trackedPage>=trackedTotal;
  }
  function closeToolbarPopovers() {
    const tocMenu=document.getElementById("tocMenu"), tocBtn=document.getElementById("tocBtn");
    const jPop=document.getElementById("jumpIssuePop"), jBtn=document.getElementById("jumpIssueBtn");
    if(tocMenu)tocMenu.hidden=true;
    if(tocBtn)tocBtn.setAttribute("aria-expanded","false");
    if(jPop)jPop.hidden=true;
    if(jBtn)jBtn.setAttribute("aria-expanded","false");
  }
  function jumpToIssue(raw) {
    const errEl=document.getElementById("jumpIssueError");
    const value=String(raw??"").trim();
    const n=parseInt(value,10);
    const totalIssues=arr(D.issues).length;
    const pageNo=Number.isInteger(n)&&n>0?plan?.issue_pages?.[String(n)]:null;
    if(!pageNo){
      if(errEl){errEl.textContent=totalIssues?`未找到问题号 ${value||"?"}（共 ${totalIssues} 个问题）`:"本报告没有未通过问题";errEl.hidden=false;}
      return false;
    }
    if(errEl)errEl.hidden=true;
    closeToolbarPopovers();
    const card=host.querySelector(`.issue-card[data-issue="${n}"]`);
    if(card){
      if(window.DFMIssueMap?.flashAfterScroll){
        window.DFMIssueMap.flashAfterScroll(card, card, "flash", 1050, "center");
      }else{
        const reduced=matchMedia("(prefers-reduced-motion: reduce)").matches;
        card.scrollIntoView({block:"center",behavior:reduced?"instant":"smooth"});
      }
      updateCurrentPage(pageNo);
    }else if(window.DFMIssueMap?.revealIssue?.(n)){
      updateCurrentPage(pageNo);
    }else scrollToPageNumber(pageNo);
    return true;
  }
  function rebuildToolbarNav(pages, currentPlan) {
    const tocMenu=document.getElementById("tocMenu");
    if(tocMenu){
      tocMenu.replaceChildren();
      const entries=[], seenKinds=new Set(), seenCats=new Set();
      arr(currentPlan?.pages).forEach((p,i)=>{
        const pageNo=i+1;
        if(p.kind==="overview"&&!seenKinds.has("overview")){seenKinds.add("overview");entries.push({label:"结论与总览",meta:`第\u00a0${pageNo}\u00a0页`,page:pageNo});}
        else if(p.kind==="category"&&!seenCats.has(p.category)){
          seenCats.add(p.category);
          const c=cats[p.category];
          if(c)entries.push({label:`${num(c.number)} ${c.name}`,meta:`${arr(c.issue_numbers).length}\u00a0个问题 · 第\u00a0${pageNo}\u00a0页`,page:pageNo});
        }else if(p.kind==="gaps"&&!seenKinds.has("gaps")){seenKinds.add("gaps");entries.push({label:"未完成与覆盖缺口",meta:`第\u00a0${pageNo}\u00a0页`,page:pageNo});}
        else if(p.kind==="summary"&&!seenKinds.has("summary")){seenKinds.add("summary");entries.push({label:"综合说明与行动项",meta:`第\u00a0${pageNo}\u00a0页`,page:pageNo});}
        else if(p.kind==="appendix"&&!seenKinds.has("appendix")){seenKinds.add("appendix");entries.push({label:"补充证据附录",meta:`第\u00a0${pageNo}\u00a0页`,page:pageNo});}
      });
      if(!entries.length&&pages.length)entries.push({label:"封面",meta:"第\u00a01\u00a0页",page:1});
      for(const item of entries){
        const btn=E("button","tb-toc-item");btn.type="button";btn.setAttribute("role","menuitem");
        btn.append(E("span","",item.label),E("span","tb-toc-meta num",item.meta));
        btn.onclick=()=>{closeToolbarPopovers();scrollToPageNumber(item.page);};
        tocMenu.append(btn);
      }
    }
    const jWrap=document.getElementById("jumpIssueWrap");
    if(jWrap)jWrap.hidden=!arr(D.issues).length;
    const openBtn=document.getElementById("openViewer"), unavail=document.getElementById("viewerUnavailableNote");
    const hasModels=arr(D.viewer?.models).length>0;
    if(openBtn)openBtn.hidden=!hasModels;
    if(unavail){
      unavail.hidden=hasModels;
      if(!hasModels)unavail.textContent=R.viewer_omitted?"未内嵌三维模型（文件体积限制）":"本次分析没有三维数据";
    }
    updateCurrentPage();
  }
  let printState = null;
  function preparePrint(dark) {
    if (!printState) {
      if(window.reportRuntime.editor?.locked)throw Error('当前文件只能阅读');
      closeToolbarPopovers();
      printState = { dark: document.documentElement.dataset.theme === "dark" };
      window.reportRuntime.clearTransient();
      window.reportRuntime.viewer?.preparePrint();
    }
    window.reportRuntime.setTheme(Boolean(dark));
  }
  function restoreReading() {
    if (!printState) return;
    window.reportRuntime.setTheme(printState.dark);
    window.reportRuntime.viewer?.restoreReading();
    printState = null;
    // afterprint also fires when cancelled; it is not proof of a saved PDF.
  }
  window.reportRuntime = {
    ready: false,
    error: null,
    document:D,host,
    createCardBack,refreshRevision,
    scrollToPage: scrollToPageNumber,
    jumpToIssue,
    repaginate:onMounted=>ready(true,onMounted),
    get imageStats(){return {...imageStats};},
    setTheme: (dark,mounting=false) => {
      dark = dark === true || dark === 'dark' || dark === 'black';
      document.documentElement.dataset.theme = dark ? "dark" : "light";
      const seg=document.getElementById("themeSeg");
      if(seg)seg.querySelectorAll("[data-t]").forEach(b=>{const on=(b.dataset.t==="dark")===dark;b.classList.toggle("on",on);b.setAttribute("aria-pressed",String(on));});
      let changed=false;
      for(const im of host.querySelectorAll('img[data-evidence]')){
        const ev=evidence[im.dataset.evidence];
        const src=(dark&&(ev.data_uri_dark??D.image_assets?.[ev.dark_image_asset]))||ev.data_uri||D.image_assets?.[ev.image_asset];
        if(im.getAttribute('src')!==src){im.src=src;changed=true;}
      }
      if(changed&&!mounting)loadImages();
      window.reportRuntime.viewer?.setTheme?.(dark);
    },
    preparePrint, waitForImages,
    restoreReading,
    clearTransient: () => {
      closeToolbarPopovers();
      window.DFMIssueMap?.resetAll?.();
      window.reportRuntime.cardRing?.close({restoreFocus:false});
      window.reportRuntime.viewer?.clearTransient();
      host.querySelectorAll('.report-selected').forEach(x=>x.classList.remove('report-selected'));
    },
  };
  document.getElementById("themeSeg")?.addEventListener("click", (e) => {
    const btn=e.target.closest("[data-t]");if(!btn)return;
    const dark=btn.dataset.t==="dark";
    window.reportRuntime.setTheme(dark);
    try{window.localStorage.setItem('dfm-report-theme',dark?'dark':'light');}catch{}
  });
  document.getElementById("tocBtn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const menu=document.getElementById("tocMenu"), btn=document.getElementById("tocBtn");
    if(!menu||!btn)return;
    const willOpen=menu.hidden;
    closeToolbarPopovers();
    menu.hidden=!willOpen;
    btn.setAttribute("aria-expanded",String(willOpen));
    if(willOpen)menu.querySelector("button")?.focus();
  });
  document.getElementById("prevPage")?.addEventListener("click", () => scrollToPageNumber(trackedPage-1));
  document.getElementById("nextPage")?.addEventListener("click", () => scrollToPageNumber(trackedPage+1));
  document.getElementById("jumpIssueBtn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const pop=document.getElementById("jumpIssuePop"), btn=document.getElementById("jumpIssueBtn"), inp=document.getElementById("jumpIssueInput"), err=document.getElementById("jumpIssueError");
    if(!pop||!btn)return;
    const willOpen=pop.hidden;
    closeToolbarPopovers();
    pop.hidden=!willOpen;
    btn.setAttribute("aria-expanded",String(willOpen));
    if(err)err.hidden=true;
    if(willOpen&&inp){inp.value="";inp.focus();}
  });
  document.getElementById("jumpIssueGo")?.addEventListener("click", () => jumpToIssue(document.getElementById("jumpIssueInput")?.value));
  document.getElementById("jumpIssueInput")?.addEventListener("keydown", (e) => {
    if(e.key==="Enter"){e.preventDefault();jumpToIssue(e.target.value);}
    if(e.key==="Escape"){e.preventDefault();closeToolbarPopovers();document.getElementById("jumpIssueBtn")?.focus();}
  });
  document.getElementById("openViewer")?.addEventListener("click", (e) => {
    window.reportRuntime.viewer?.open({issueNumber:window.reportRuntime.selectedIssueNumber||undefined,opener:e.currentTarget});
  });
  document.addEventListener("click", (e) => {
    if(!e.target.closest(".tb-pop-wrap"))closeToolbarPopovers();
    const issueLink=e.target.closest?.('a[data-ref-kind="issue"]');
    if(issueLink&&host.contains(issueLink)&&issueLink.dataset.refIndex){
      e.preventDefault();
      jumpToIssue(issueLink.dataset.refIndex);
    }
  });
  document.addEventListener("keydown", (e) => {
    if(e.key==="Escape")closeToolbarPopovers();
  });
  window.addEventListener("scroll", () => {
    if(!scrollSyncRaf)scrollSyncRaf=requestAnimationFrame(()=>{scrollSyncRaf=0;updateCurrentPage();});
  }, {passive:true});
  window.addEventListener("beforeprint", () => { if (!printState) preparePrint(false); });
  window.addEventListener("afterprint", restoreReading);
  document.getElementById("print")?.addEventListener("click", async () => {
    if(window.reportRuntime.editor){await window.reportRuntime.editor.exportPDF();return;}
    if(window.reportRuntime.editor?.locked)return;
    await window.reportRuntime.editor?.flush();
    preparePrint(false);
    try {
      await waitForImages();
      window.print();
    } finally {
      restoreReading();
    }
  });
  document.addEventListener('report-selection-change',e=>{window.reportRuntime.selectedIssueNumber=e.detail?.issueNumber;});
  // Match the theme set before paint.
  {
    const initDark = document.documentElement.dataset.theme === "dark";
    const seg = document.getElementById("themeSeg");
    if (seg) seg.querySelectorAll("[data-t]").forEach(b => { const on = (b.dataset.t === "dark") === initDark; b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); });
  }
  ready().then(async()=>{
    const rt=window.reportRuntime;
    if(window.installReportEditor)rt.editor=await window.installReportEditor(rt);
    if(window.installReportCardRing)rt.cardRing=window.installReportCardRing(rt);
    if(window.ReportViewer)rt.viewer=window.ReportViewer.install({document:D,host,getPagePlan:()=>plan});
    try{const saved=window.localStorage.getItem('dfm-report-theme')||window.localStorage.getItem('dfm-report-theme:'+window.location.pathname);const wantDark=saved==='dark';if((saved==='dark'||saved==='light')&&(document.documentElement.dataset.theme==='dark')!==wantDark)rt.setTheme(wantDark);}catch{}
    if(rt.error)throw Error(rt.error);
    rt.interactiveReady=true;
  }).catch(failed);
})();
