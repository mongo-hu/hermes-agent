/* Offline pure-text in-place edits (Spec 5.6) and PDF export dialog (Spec 5.7).
   Engineering facts and the original artifact stay read-only. */
(() => {
  'use strict';
  const safeJSON = value => JSON.stringify(value).replace(/</g, '\\u003c').replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029');
  // SHA-256 also works in a controlled about:blank renderer without SubtleCrypto.
  async function digest(text) {
    const bytes = new TextEncoder().encode(text);
    if (globalThis.crypto?.subtle) return [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(x=>x.toString(16).padStart(2,'0')).join('');
    const K=[0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2];
    const H=[0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19], data=new Uint8Array(Math.ceil((bytes.length+9)/64)*64),w=new Uint32Array(64),ror=(v,n)=>(v>>>n)|(v<<(32-n));
    data.set(bytes);data[bytes.length]=128;const view=new DataView(data.buffer);view.setUint32(data.length-8,Math.floor(bytes.length/0x20000000));view.setUint32(data.length-4,bytes.length*8);
    for(let offset=0;offset<data.length;offset+=64){
      for(let i=0;i<16;i++)w[i]=view.getUint32(offset+i*4);
      for(let i=16;i<64;i++){const a=w[i-15],b=w[i-2];w[i]=(w[i-16]+(ror(a,7)^ror(a,18)^(a>>>3))+w[i-7]+(ror(b,17)^ror(b,19)^(b>>>10)))>>>0;}
      let[a,b,c,d,e,f,g,h]=H;
      for(let i=0;i<64;i++){const t1=(h+(ror(e,6)^ror(e,11)^ror(e,25))+((e&f)^(~e&g))+K[i]+w[i])>>>0,t2=((ror(a,2)^ror(a,13)^ror(a,22))+((a&b)^(a&c)^(b&c)))>>>0;h=g;g=f;f=e;e=(d+t1)>>>0;d=c;c=b;b=a;a=(t1+t2)>>>0;}
      [a,b,c,d,e,f,g,h].forEach((v,i)=>H[i]=(H[i]+v)>>>0);
    }
    return H.map(x=>x.toString(16).padStart(8,'0')).join('');
  }
  window.installReportEditor = async runtime => {
    const D=runtime.document,host=runtime.host;
    let timer=null,composing=false,changed=false,working=Promise.resolve(),saving=null,preparing=false,sequence=0,locked=false;
    let lockReason=null,transientNotice=null,largeDismissed=false;
    const savedText=()=>safeJSON({categories:(D.categories||[]).map(c=>({interpretation:c.interpretation,manual_note:c.manual_note||''})),summary:D.summary});
    let committed=savedText();

    function syncDirtyIndicator(){
      const badge=document.getElementById('unsavedBadge');
      if(badge)badge.hidden=savedText()===committed;
    }
    function syncSaveButton(){
      const btn=document.getElementById('saveHtml');if(!btn)return;
      const busy=Boolean(saving)||preparing;
      btn.disabled=locked||busy||(!runtime.ready&&!!runtime.error);btn.textContent=busy?'正在另存…':'另存 HTML';
      btn.setAttribute('aria-busy',String(busy));
    }
    function syncPrintButton(){
      const btn=document.getElementById('print');
      if(!btn)return;
      if(locked){btn.disabled=true;btn.textContent='导出 PDF';return;}
      if(!runtime.ready){btn.disabled=true;btn.textContent=runtime.error?'无法导出 PDF':'正在排版';return;}
      btn.disabled=false;btn.textContent='导出 PDF';
    }
    function renderBanner(){
      let bar=document.getElementById('reportNotice');
      if(!bar){
        bar=document.createElement('div');bar.id='reportNotice';bar.className='report-banner screen-only';bar.setAttribute('role','status');
        const txt=document.createElement('span');txt.id='reportNoticeText';
        const act=document.createElement('span');act.id='reportNoticeActions';
        bar.append(txt,act);document.querySelector('.report-toolbar')?.after(bar);
      }
      const txt=document.getElementById('reportNoticeText')||bar;
      const act=document.getElementById('reportNoticeActions');
      const setBar=(text,level,buttons=[])=>{
        bar.hidden=false;bar.className='report-banner screen-only'+(level?' level-'+level:'');
        txt.textContent=text;if(act)act.replaceChildren(...buttons);
      };
      // Spec 5.4 priority: integrity mismatch > newer schema version > repaginating > large file > transient message.
      if(lockReason==='tamper'){setBar('此文件内容校验不一致，可能被其他程序修改过。可以继续阅读，编辑和导出 PDF 已停用。','error');return;}
      if(lockReason==='version'){setBar('此文件由较新版本生成，当前只能阅读。','error');return;}
      if(runtime.error){setBar(runtime.error,'error');return;}
      if(!runtime.ready){setBar('正在排版，完成后可导出 PDF','info');return;}
      if(transientNotice){setBar(transientNotice.text,transientNotice.level||'info',transientNotice.buttons||[]);return;}
      const grade=D.report?.resource_grade;
      if(grade?.large_file&&!largeDismissed){
        const mb=Math.max(1,Math.round((grade.delivery_bytes||0)/(1024*1024)));
        const ok=document.createElement('button');ok.type='button';ok.textContent='知道了';
        ok.onclick=()=>{largeDismissed=true;renderBanner();};
        setBar(`文件约 ${mb} MB，打开、翻页和导出 PDF 可能较慢。`,'',[ok]);
        return;
      }
      bar.hidden=true;txt.textContent='';if(act)act.replaceChildren();
    }
    function message(text,permanent=false,buttons=[]){
      if(permanent){renderBanner();return;}
      transientNotice={text,level:'info',buttons};
      renderBanner();
    }
    function clearTransientMessage(){transientNotice=null;renderBanner();}

    function target(path){
      const keys=JSON.parse(path);
      if(keys[0]==='categories'&&Number.isInteger(keys[1])&&D.categories[keys[1]]){
        const c=D.categories[keys[1]];
        if(keys.length===3&&keys[2]==='manual_note')return {object:c,key:'manual_note'};
        if(keys.length===4&&keys[2]==='interpretation'&&keys[3]==='text'&&['generated','succeeded'].includes(c.interpretation?.status))return {object:c.interpretation,key:'text',ai:true};
      }
      if(keys[0]==='summary'){
        if(!D.summary)D.summary={ai:{status:'disabled',text:''},manual_note:'',actions:[]};
        if(keys.length===2&&['manual_note','actions'].includes(keys[1]))return {object:D.summary,key:keys[1],actions:keys[1]==='actions'};
        if(keys.length===3&&keys[1]==='ai'&&keys[2]==='text'&&['generated','succeeded'].includes(D.summary?.ai?.status))return {object:D.summary.ai,key:'text',ai:true};
      }
      return null;
    }
    const getValue=t=>t.actions?(t.object.actions||[]).map(x=>typeof x==='string'?x:x.text||'').join('\n'):String(t.object[t.key]||'');
    function read(node){
      function plain(parent){
        let value='';
        [...parent.childNodes].forEach((child,index)=>{
          if(child.nodeType===Node.TEXT_NODE){value+=child.data;return;}
          if(child.nodeType!==Node.ELEMENT_NODE)return;
          if(child.tagName==='BR'){
            // Chromium puts a placeholder BR inside the final empty DIV.
            if(parent.childNodes.length===1&&/^(DIV|P)$/.test(parent.tagName))return;
            if(!child.nextSibling&&child.previousSibling?.nodeName==='BR')return;
            value+='\n';return;
          }
          if(/^(DIV|P)$/.test(child.tagName)&&index>0)value+='\n';
          value+=plain(child);
        });return value;
      }
      return plain(node).replace(/\r\n?/g,'\n').replace(/\u00a0/g,' ');
    }
    function capture(node){
      if(locked||saving||!node?.dataset.editPath)return;
      const t=target(node.dataset.editPath);if(!t)return;
      const text=read(node),previous=node._editText;
      if(text===previous)return;
      if(node.dataset.inlineDraftAction==='true'){
        if(!text.trim()){node._editText=text;return;}
        const existing=Array.isArray(t.object.actions)?[...t.object.actions]:[];
        const baseOffset=existing.length?existing.map(x=>typeof x==='string'?x:x.text||'').join('\n').length+1:0;
        existing.push(text);
        t.object.actions=existing;
        delete node.dataset.inlineDraftAction;
        node.dataset.editStart=String(baseOffset);
        node.dataset.editEnd=String(baseOffset+text.length);
        node._editText=text;
        changed=true;runtime.ready=false;syncPrintButton();syncDirtyIndicator();renderBanner();
        const r=document.getElementById('readiness');if(r)r.textContent='正在排版';
        return;
      }
      const old=getValue(t),start=Number(node.dataset.editStart||0),end=Number(node.dataset.editEnd??old.length);
      const next=old.slice(0,start)+text+old.slice(end);
      if(next===old)return;
      t.object[t.key]=t.actions?next.split('\n'):next;
      const delta=next.length-old.length;
      if(delta)for(const sibling of host.querySelectorAll('[data-edit-path]')){
        if(sibling===node||sibling.dataset.editPath!==node.dataset.editPath)continue;
        if(Number(sibling.dataset.editStart)>=end){sibling.dataset.editStart=String(Number(sibling.dataset.editStart)+delta);sibling.dataset.editEnd=String(Number(sibling.dataset.editEnd)+delta);}
      }
      node.dataset.editEnd=String(start+text.length);node._editText=text;
      if(t.ai){t.object.provenance='AI 生成 · 人工修改 · 未经工程确认';t.object.human_modified=true;node.closest('.ai')?.querySelector('.tag')?.replaceChildren(document.createTextNode(t.object.provenance));}
      changed=true;runtime.ready=false;syncPrintButton();syncDirtyIndicator();renderBanner();
      const r=document.getElementById('readiness');if(r)r.textContent='正在排版';
    }
    function bindEditableNode(node){
      const t=target(node.dataset.editPath);if(!t||locked){node.removeAttribute('contenteditable');return;}
      node.contentEditable='plaintext-only';node.spellcheck=false;node.setAttribute('aria-label',node.dataset.editLabel||'编辑文字');node._editText=read(node);
      node.oninput=()=>{capture(node);schedule();};
      node.oncompositionstart=()=>{composing=true;clearTimeout(timer);};
      node.oncompositionend=()=>{composing=false;capture(node);schedule();};
      node.onbeforeinput=e=>{if(e.inputType?.startsWith('format'))e.preventDefault();};
      node.onpaste=e=>{e.preventDefault();document.execCommand('insertText',false,e.clipboardData.getData('text/plain'));};
      node.ondrop=e=>{e.preventDefault();};
    }
    function rememberSelection(){
      const node=document.activeElement,selection=window.getSelection();
      if(!node?.dataset.editPath||!selection?.rangeCount||!node.contains(selection.anchorNode)||!node.contains(selection.focusNode))return null;
      const offset=(end,count)=>{const range=document.createRange();range.selectNodeContents(node);range.setEnd(end,count);return Number(node.dataset.editStart||0)+read(range.cloneContents()).length;};
      return {node,path:node.dataset.editPath,anchor:offset(selection.anchorNode,selection.anchorOffset),focus:offset(selection.focusNode,selection.focusOffset),x:scrollX,y:scrollY};
    }
    function restoreSelection(saved){
      if(!saved)return;
      // Restore by source offset unless the caret moved during asynchronous reflow.
      if(document.activeElement!==document.body&&document.activeElement!==saved.node)return;
      const nodes=[...host.querySelectorAll('[data-edit-path]')].filter(n=>n.dataset.editPath===saved.path);
      const point=offset=>{
        const node=nodes.find(n=>offset>=Number(n.dataset.editStart)&&offset<=Number(n.dataset.editEnd));if(!node)return null;
        let remaining=offset-Number(node.dataset.editStart),walker=document.createTreeWalker(node,NodeFilter.SHOW_TEXT),text;
        while((text=walker.nextNode())){if(remaining<=text.length)return {node,text,offset:remaining};remaining-=text.length;}
        return {node,text:node,offset:node.childNodes.length};
      };
      const anchor=point(saved.anchor),focus=point(saved.focus);if(!anchor||!focus)return;
      focus.node.focus({preventScroll:true});window.getSelection().setBaseAndExtent(anchor.text,anchor.offset,focus.text,focus.offset);window.scrollTo(saved.x,saved.y);
    }
    function queueEdits(){
      clearTimeout(timer);timer=null;
      host.querySelectorAll('[contenteditable]').forEach(capture);
      // Drop empty trailing action lines created by deleting all text in an item.
      if(Array.isArray(D.summary?.actions)){
        const cleaned=D.summary.actions.filter(x=>String(typeof x==='string'?x:x?.text||'').trim().length>0);
        if(cleaned.length!==D.summary.actions.length){D.summary.actions=cleaned;changed=true;}
      }
      if(changed){changed=false;working=working.then(async()=>{const selection=rememberSelection();await runtime.repaginate(()=>{refresh();restoreSelection(selection);});refresh();});}
    }
    async function flush(){
      // A freshly mounted page accepts edits before its images finish decoding.
      // Include edits already consumed by a newer debounced layout, too.
      let pending;
      do{
        if(composing){document.activeElement?.blur();await new Promise(r=>setTimeout(r,0));if(composing)throw Error('请先完成当前中文输入');}
        queueEdits();
        pending=working;
        await pending;
        await runtime.waitForImages();
      }while(changed||composing||pending!==working);
      syncDirtyIndicator();syncPrintButton();renderBanner();
      if(!runtime.ready||runtime.error)throw Error('排版尚未完成，请稍后再试');
    }
    function schedule(){clearTimeout(timer);if(!composing)timer=setTimeout(()=>flush().catch(e=>message(e.message)),1000);}

    /* Spec 5.6: Clicking an empty-field add trigger creates an in-place editable
       slot directly on the page — never a modal popup. */
    function startInlineAdd(button){
      const path=button.dataset.addEdit,t=target(path);if(!t||locked)return;
      const stage=button.closest('.stage');if(!stage)return;
      const keys=JSON.parse(path);
      // Avoid duplicating an already-open draft for the same path.
      const existingDraft=stage.querySelector(`.inline-draft-note [data-edit-path]`);
      if(existingDraft&&existingDraft.dataset.editPath===path){existingDraft.focus();return;}
      let editorNode=null,wrapper=null;
      if(keys[0]==='categories'&&keys[2]==='manual_note'){
        const container=stage.querySelector('[data-category-notes]')||stage.querySelector('.category-left')||stage.querySelector('.ckcol');
        if(!container)return;
        wrapper=document.createElement('div');wrapper.className='v g4 inline-draft-note';
        const heading=document.createElement('div');heading.className='b7 f13';heading.textContent='本类人工备注';
        editorNode=document.createElement('p');editorNode.className='body-text';
        editorNode.dataset.editPath=path;editorNode.dataset.editStart='0';editorNode.dataset.editEnd='0';
        editorNode.dataset.editLabel='本类人工备注';editorNode.dataset.placeholder='输入本类人工备注…';
        wrapper.append(heading,editorNode);
        const oc=container.querySelector('.oc');
        if(oc)container.insertBefore(wrapper,oc);else container.append(wrapper);
      }else if(keys[0]==='summary'&&keys[1]==='manual_note'){
        const left=stage.querySelector('[data-summary-left]')||stage.querySelector('.flow-columns > div');
        if(!left)return;
        wrapper=document.createElement('div');wrapper.className='v g8 inline-draft-note';
        const h=document.createElement('div');h.className='h jb ac';
        const s1=document.createElement('span');s1.className='f15 b7';s1.textContent='人工备注';
        const s2=document.createElement('span');s2.className='tag';s2.textContent='人工填写';
        h.append(s1,s2);
        editorNode=document.createElement('p');editorNode.className='jz';editorNode.style.lineHeight='1.75';
        editorNode.dataset.editPath=path;editorNode.dataset.editStart='0';editorNode.dataset.editEnd='0';
        editorNode.dataset.editLabel='人工备注';editorNode.dataset.placeholder='输入人工备注…';
        wrapper.append(h,editorNode);
        const refLine=left.querySelector('.mt-a');
        if(refLine)left.insertBefore(wrapper,refLine);else left.append(wrapper);
      }else if(keys[0]==='summary'&&keys[1]==='actions'){
        const right=stage.querySelector('[data-summary-right]')||stage.querySelector('.flow-columns > div:last-child');
        if(!right)return;
        const count=Array.isArray(D.summary?.actions)?D.summary.actions.length:0;
        const record=right.querySelector('[data-summary-record]')||right.lastElementChild;
        wrapper=document.createElement('div');wrapper.className='inline-draft-note';
        if(!right.querySelector('[data-actions-heading]')){
          const h=document.createElement('div');h.className='h jb ac';h.dataset.actionsHeading='true';h.style.marginBottom='calc(4*var(--u))';
          const s1=document.createElement('span');s1.className='f15 b7';s1.textContent='行动项';
          const s2=document.createElement('span');s2.className='tag';s2.textContent='人工填写';
          h.append(s1,s2);wrapper.append(h);
        }
        const row=document.createElement('div');row.className='act';
        const badge=document.createElement('span');badge.className='o';badge.textContent=String(count+1);
        editorNode=document.createElement('span');
        editorNode.dataset.editPath=path;editorNode.dataset.inlineDraftAction='true';
        editorNode.dataset.editLabel='行动项';editorNode.dataset.placeholder='输入行动项内容…';
        row.append(badge,editorNode);wrapper.append(row);
        if(record&&record!==right)right.insertBefore(wrapper,record);else right.append(wrapper);
      }
      if(!editorNode||!wrapper)return;
      button.hidden=true;
      bindEditableNode(editorNode);
      editorNode.addEventListener('blur',()=>{
        if(!read(editorNode).trim()){wrapper.remove();button.hidden=false;}
      });
      editorNode.addEventListener('keydown',e=>{
        if(e.key==='Escape'&&!read(editorNode).trim()){e.preventDefault();wrapper.remove();button.hidden=false;button.focus();}
      });
      editorNode.focus();
    }

    function refresh(){
      // Empty narrative fields have no body box. Their add actions occupy the
      // existing header/body gutter without covering facts or one another.
      for(const stage of host.querySelectorAll('.stage')){
        const head=stage.querySelector('.rh');if(!head)continue;
        let strip=head.querySelector('.report-edit-entries');
        const buttons=[...stage.querySelectorAll('[data-add-edit]')];
        if(buttons.length&&!strip){strip=document.createElement('div');strip.className='report-edit-entries screen-only';head.style.position='relative';head.append(strip);}
        if(strip)for(const button of buttons)strip.append(button);
      }
      for(const node of host.querySelectorAll('[data-edit-path]'))bindEditableNode(node);
      for(const button of host.querySelectorAll('[data-add-edit]')){
        button.disabled=locked;
        button.onclick=()=>startInlineAdd(button);
      }
      syncSaveButton();
      syncDirtyIndicator();syncPrintButton();renderBanner();
    }

    async function serialize(){
      await runtime.waitForImages();
      window.DFMReportDistribution?.resetAll();
      const planText=safeJSON(runtime.pagePlan),planDigest=await digest(planText);
      // The on-screen pages and measurement probes are discarded on save.
      // Copy the shell directly instead of cloning every rendered image and SVG.
      const measure=document.getElementById('measure');
      const shell=node=>{
        if(node===host||node===measure)return node.cloneNode(false);
        if(!node.contains(host)&&!node.contains(measure))return node.cloneNode(true);
        const copy=node.cloneNode(false);
        for(const child of node.childNodes)copy.append(shell(child));
        return copy;
      };
      const clone=shell(document.documentElement);
      clone.dataset.theme='light';clone.classList.remove('distribution-has-zoomed');clone.removeAttribute('style');clone.querySelector('body')?.removeAttribute('style');
      clone.querySelectorAll('[data-report-transient]').forEach(n=>n.remove());
      const notice=clone.querySelector('#reportNotice');if(notice){notice.hidden=true;const nt=notice.querySelector('#reportNoticeText'),na=notice.querySelector('#reportNoticeActions');if(nt)nt.textContent='';if(na)na.replaceChildren();}
      const toc=clone.querySelector('#tocMenu');if(toc){toc.hidden=true;toc.replaceChildren();}
      const jpop=clone.querySelector('#jumpIssuePop');if(jpop)jpop.hidden=true;
      const unsaved=clone.querySelector('#unsavedBadge');if(unsaved)unsaved.hidden=true;
      const tseg=clone.querySelector('#themeSeg');
      if(tseg)tseg.querySelectorAll('[data-t]').forEach(b=>{const isL=b.dataset.t==='light';if(isL)b.className='on';else b.removeAttribute('class');b.setAttribute('aria-pressed',String(isL));});
      clone.querySelector('#pagePlan').textContent=planText;
      const rEl=clone.querySelector('#readiness');if(rEl)rEl.textContent='正在排版';
      const pEl=clone.querySelector('#print');if(pEl){pEl.disabled=true;pEl.textContent='正在排版';}
      const sEl=clone.querySelector('#saveHtml');if(sEl){sEl.disabled=true;sEl.textContent='另存 HTML';sEl.setAttribute('aria-busy','false');}
      clone.querySelectorAll('[contenteditable]').forEach(n=>n.removeAttribute('contenteditable'));
      // Include size and digits in the byte count. Never drop assets on offline edits.
      for(let pass=0;pass<12;pass++){
        const docText=safeJSON(D),integrity={algorithm:'sha256',document:await digest(docText),page_plan:planDigest};
        clone.querySelector('#reportDocument').textContent=docText;clone.querySelector('#reportIntegrity').textContent=safeJSON(integrity);
        const html='<!doctype html>\n'+clone.outerHTML,bytes=new TextEncoder().encode(html).byteLength,grade=D.report.resource_grade;
        if(!grade)return html;
        const over=bytes>(grade.soft_limit_bytes??50*1024*1024),large=bytes>(grade.large_limit_bytes??100*1024*1024);
        if(grade.delivery_bytes===bytes&&grade.over_soft_limit===over&&grade.large_file===large)return html;
        grade.delivery_bytes=bytes;grade.over_soft_limit=over;grade.large_file=large;
      }
      throw Error('文件大小记录未能稳定，请重试另存');
    }
    async function applyRevision(){
      if(!runtime.refreshRevision())await runtime.repaginate();
    }
    async function restoreRevision(){
      const {old,grade}=saving;
      saving=null;
      for(const [key,value] of Object.entries(old)){
        if(value===undefined)delete D.report[key];else D.report[key]=value;
      }
      if(grade)D.report.resource_grade=grade;
      try{await applyRevision();}finally{refresh();}
    }
    async function prepareSave(){
      if(locked)throw Error('当前文件只能阅读');if(saving||preparing)throw Error('另存正在进行');
      preparing=true;syncSaveButton();
      try{
      // Paint save feedback before either client serializes a large report.
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      await flush();runtime.clearTransient();
      const old={local_revision:D.report.local_revision,saved_date:D.report.saved_date},content=savedText();
      const grade=D.report.resource_grade;
      saving={token:String(++sequence),old,content,grade:grade&&{...grade}};
      try{
      if(content!==committed){D.report.local_revision=(D.report.local_revision||0)+1;D.report.saved_date=new Date().toISOString().slice(0,10);await applyRevision();}
      host.querySelectorAll('[contenteditable]').forEach(n=>n.contentEditable='false');
      const html=await serialize(),filename=`${D.report.display_name}_DFM报告_${D.report.public_id}_修订${D.report.local_revision||0}.html`.replace(/[<>:"/\\|?*\u0000-\u001f]/g,'_');
      return {html,filename,token:saving.token,bytes:new TextEncoder().encode(html).byteLength};
      }catch(error){
        await restoreRevision();throw error;
      }
      }finally{preparing=false;syncSaveButton();}
    }
    async function finishSave(token,success){
      if(!saving||saving.token!==token)return false;
      // Commit the prepared revision without paginating again.
      if(success){committed=saving.content;saving=null;refresh();return true;}
      await restoreRevision();return true;
    }
    async function save(){
      let prepared;
      try{
        // Ask for a destination while the click still carries user activation.
        // On supported browsers cancellation is observable and never advances a revision.
        const picker=window.showSaveFilePicker?window.showSaveFilePicker({suggestedName:`${D.report.display_name}_DFM报告_${D.report.public_id}_修订${(D.report.local_revision||0)+(savedText()!==committed?1:0)}.html`.replace(/[<>:"/\\|?*\u0000-\u001f]/g,'_'),types:[{description:'离线HTML报告',accept:{'text/html':['.html']}}]}):null;
        const handle=picker?await picker:null;
        if(handle&&location.protocol==='file:'&&handle.name===decodeURIComponent(location.pathname.split('/').pop()))throw Error('请使用新文件名另存，保留原报告');
        prepared=await prepareSave();
        if(handle){const writer=await handle.createWritable();await writer.write(prepared.html);await writer.close();await finishSave(prepared.token,true);const ok=document.createElement('button');ok.type='button';ok.textContent='知道了';ok.onclick=clearTransientMessage;message('已另存当前内容',false,[ok]);}
        else{
          const a=document.createElement('a'),url=URL.createObjectURL(new Blob([prepared.html],{type:'text/html;charset=utf-8'}));a.href=url;a.download=prepared.filename;a.click();setTimeout(()=>URL.revokeObjectURL(url),60000);
          // Download-only browsers cannot tell whether a user cancelled their
          // save dialog. Keep the open file's baseline until explicit acknowledgement.
          const yes=document.createElement('button'),no=document.createElement('button');yes.type=no.type='button';yes.textContent='下载已完成';no.textContent='已取消';
          const done=async ok=>{await finishSave(prepared.token,ok);const closeBtn=document.createElement('button');closeBtn.type='button';closeBtn.textContent='知道了';closeBtn.onclick=clearTransientMessage;message(ok?'已确认另存当前内容':'已取消另存',false,[closeBtn]);};
          yes.onclick=()=>done(true);no.onclick=()=>done(false);
          message('已发起下载。下载完成后请确认；取消下载不会增加当前修订号。',false,[yes,no]);
        }
      }catch(e){if(prepared)await finishSave(prepared.token,false);if(e.name!=='AbortError'){const ok=document.createElement('button');ok.type='button';ok.textContent='知道了';ok.onclick=clearTransientMessage;message(e.message,false,[ok]);}}
    }
    async function exportPDF(){
      if(locked||saving)return;
      const run=async dark=>{
        window.DFMReportDistribution?.resetAll();
        runtime.preparePrint(dark);
        let restored=false;
        const cleanup=()=>{if(!restored){restored=true;runtime.restoreReading();}};
        window.addEventListener('afterprint',cleanup,{once:true});
        try{await runtime.waitForImages();window.print();}catch(e){cleanup();throw e;}
      };
      let skip=false,savedDark=false;
      try{skip=localStorage.getItem('dfm-report-hide-print-help')==='true';savedDark=localStorage.getItem('dfm-report-print-dark')==='true';}catch{}
      if(skip){await flush();return run(savedDark);}
      if(!changed&&(!runtime.ready||runtime.error)){await flush();return;}
      const initialFlush=flush().catch(error=>{message(error.message);return false;});
      document.querySelector('.report-dialog-backdrop')?.remove();
      const backdrop=document.createElement('div');backdrop.className='report-dialog-backdrop screen-only';backdrop.dataset.reportTransient='true';
      const dialog=document.createElement('div');dialog.className='report-print-help';dialog.setAttribute('role','dialog');dialog.setAttribute('aria-modal','true');dialog.setAttribute('aria-label','导出 PDF');
      const title=document.createElement('strong');title.className='rph-title';title.textContent='导出 PDF';
      const detail=document.createElement('p');detail.className='rph-desc';detail.textContent='在打印窗口选择“另存为 PDF”；纸张保持默认（本报告已设为 16:9）；边距选“无”；勾选“背景图形”。';
      const dark=document.createElement('input'),remember=document.createElement('input');dark.type=remember.type='checkbox';
      const option=(control,text,sub='')=>{
        const label=document.createElement('label');label.className='rph-opt';
        const span=document.createElement('span');span.append(document.createTextNode(text));
        if(sub){const s=document.createElement('span');s.className='rph-sub';s.textContent=sub;span.append(s);}
        label.append(control,span);return label;
      };
      const actions=document.createElement('div');actions.className='rph-actions';
      const cancel=document.createElement('button'),proceed=document.createElement('button');
      cancel.type=proceed.type='button';cancel.className='tb-btn';proceed.className='tb-btn tb-pri';
      cancel.textContent='取消';proceed.textContent='继续打印';
      const closeDialog=()=>{backdrop.remove();document.getElementById('print')?.focus();};
      cancel.onclick=closeDialog;
      backdrop.onclick=e=>{if(e.target===backdrop)closeDialog();};
      proceed.onclick=async()=>{
        if(proceed.disabled)return;proceed.disabled=true;
        try{
          await initialFlush;
          await flush();
          try{
            localStorage.setItem('dfm-report-hide-print-help',String(remember.checked));
            localStorage.setItem('dfm-report-print-dark',String(dark.checked));
          }catch{}
          backdrop.remove();await run(dark.checked);document.getElementById('print')?.focus();
        }catch(error){message(error.message);proceed.disabled=false;}
      };
      dialog.onkeydown=e=>{if(e.key==='Escape'){e.preventDefault();closeDialog();}if(e.key==='Tab'){const nodes=[dark,remember,cancel,proceed],index=nodes.indexOf(document.activeElement);if(e.shiftKey&&index===0){e.preventDefault();proceed.focus();}if(!e.shiftKey&&index===3){e.preventDefault();dark.focus();}}};
      actions.append(cancel,proceed);
      const largeReport=(runtime.pagePlan?.pages?.length||0)>=100||(D.issues?.length||0)>=200;
      const darkSub='默认导出白色；选中时黑底整页，适合电子存档，不建议打印到纸上'+(largeReport?'。页数很多时导出黑色 PDF 会占用较多内存，建议导出白色。':'');
      dialog.append(title,detail,option(dark,'按黑色导出',darkSub),option(remember,'不再提示'),actions);
      backdrop.append(dialog);document.body.append(backdrop);dark.focus();
    }
    window.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='p'){e.preventDefault();exportPDF().catch(e=>message(e.message));}},true);
    const integrityNode=document.getElementById('reportIntegrity');
    if(integrityNode){
      try{const expected=JSON.parse(integrityNode.textContent);if(expected.document!==await digest(document.getElementById('reportDocument').textContent)||expected.page_plan!==await digest(document.getElementById('pagePlan').textContent))locked=true;}catch{locked=true;}
    }else locked=true;
    if(D.schema_version!=='dfm.report-document/v2'){locked=true;lockReason='version';}
    else if(locked){lockReason='tamper';}
    const saveBtn=document.getElementById('saveHtml');if(saveBtn)saveBtn.onclick=save;
    const api={refresh,flush,prepareSave,finishSave,serialize,exportPDF,renderBanner,get locked(){return locked;},get dirty(){return savedText()!==committed;},get saving(){return Boolean(saving)||preparing;},digest};
    refresh();
    return api;
  };
})();
