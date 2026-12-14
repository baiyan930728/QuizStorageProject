/* Shared by both bank views. The server owns the revision and resolves every ID. */
(() => {
  const list=document.getElementById('list');
  const open=document.createElement('button');
  open.id='basket-open';
  open.innerHTML='<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M2 9h20l-3 11H5L2 9ZM6 9l5-6m7 6-5-6M9 12v5m6-5v5"/></svg>题目篮 <b>0</b>';
  const dialog=document.createElement('dialog');
  dialog.id='basket-editor';
  dialog.setAttribute('aria-labelledby','basket-heading');
  dialog.innerHTML=`
    <header><div><h2 id="basket-heading">预览与编辑</h2><small id="bk-count"></small></div>
      <div class="bk-switch"><button data-edition="student">学生版</button><button data-edition="teacher">教师版</button></div>
      <button class="bk-close" aria-label="关闭题目篮" data-close>×</button>
    </header>
    <div class="bk-main">
      <nav aria-label="题号导航"><strong>题号</strong><small>拖动排序</small><div id="bk-index"></div></nav>
      <div class="bk-options">
        <label>资料名称<input id="bk-title" maxlength="100" required placeholder="同时用作文件名和首页标题"></label>
        <label class="bk-source"><input type="checkbox" id="bk-source">题干开头显示来源</label>
        <div class="bk-all">统一留白 <input type="number" id="bk-all" min="0" max="30" aria-label="统一留白行数"> 行 <button id="bk-apply">应用到全部</button></div>
        <div id="bk-items"></div>
      </div>
      <div class="bk-view">
        <div class="bk-pager"><strong>A4 分页预览</strong><button id="bk-prev" aria-label="上一页">‹</button>
          <span id="bk-pages"></span><button id="bk-next" aria-label="下一页">›</button>
          <select id="bk-zoom" aria-label="预览缩放"><option value="fit">适合宽度</option><option value="page">整页</option><option value="125">125%</option><option value="160">160%</option></select>
        </div>
        <div id="bk-paper"><img alt="当前 PDF 页面" hidden><p id="bk-empty"></p></div>
      </div>
    </div>
    <footer><button id="bk-clear">清空题目篮</button><span id="bk-state" role="status"></span>
      <button data-close>返回题库</button><button id="bk-word">下载 Word</button><button id="bk-pdf">下载 PDF</button></footer>`;
  document.body.append(open,dialog);
  const el=id=>dialog.querySelector('#bk-'+id);
  const image=el('paper').querySelector('img');
  let basket, preview, page=0, selected=0, pending=Promise.resolve(), timer, saving=0, generation=0;
  let epoch=0, dragging=null, rendering=false, rerender=false, downloading=false;
  const field=()=>basket.teacher?'teacherLines':'studentLines';
  const post=(url,body)=>api('/api/basket'+url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  function status(text,error=false){
    el('state').textContent=text;
    el('state').classList.toggle('bk-error',error);
  }
  function buttons(){
    const ids=new Set(basket?.items.map(q=>q.id));
    open.querySelector('b').textContent=ids.size;
    for(const b of list.querySelectorAll('[data-basket]')){
      const included=ids.has(b.dataset.basket);
      b.textContent=included?'✓ 已加入题目篮':'＋ 加入题目篮';
      b.setAttribute('aria-pressed',String(included));
      b.disabled=!basket;
    }
    el('pdf').disabled=!preview||saving>0;
    el('word').disabled=!basket?.items.length||saving>0||downloading;
    el('clear').disabled=el('apply').disabled=!basket?.items.length;
  }
  new MutationObserver(buttons).observe(list,{childList:true});
  async function load(){
    basket=await api('/api/basket');
    buttons();
  }
  function showPage(n,locate=false){
    const total=preview?.pages.length||0;
    page=Math.max(0,Math.min(n,total-1));
    el('prev').disabled=page===0;
    el('next').disabled=page+1>=total;
    el('pages').textContent=total?`第 ${page+1} / ${total} 页`:'—';
    image.hidden=!total;
    if(total){
      const offset=locate?preview.offsets?.[selected+1]||0:0;
      image.onload=()=>{el('paper').scrollTop=Math.max(0,image.clientHeight*offset-36)};
      image.src='data:image/jpeg;base64,'+preview.pages[page];
      image.alt=`第 ${page+1} 页，共 ${total} 页`;
      el('paper').scrollTop=0;
    } else image.removeAttribute('src');
    el('empty').hidden=!!total;
    el('empty').textContent=basket.items.length?'正在生成实际分页预览…':'还没有题目，请返回题库添加。';
    dialog.querySelectorAll('[data-position]').forEach((node,i)=>{
      const pos=preview?.positions[i+1];
      node.textContent=pos?'第 '+pos+' 页':'';
    });
    buttons();
  }
  function schedule(delay=550){
    clearTimeout(timer);
    generation++;
    preview=null;
    if(!dialog.open)return;
    showPage(0);
    if(!basket.items.length){status('');return}
    timer=setTimeout(updatePreview,delay);
  }
  async function updatePreview(){
    if(rendering){rerender=true;return}
    if(!dialog.open||!basket.items.length)return;
    const token=generation;
    rendering=true;
    try{
      await pending;
      if(token!==generation||!dialog.open)return;
      status('正在排版…');
      const result=await post('/preview',{revision:basket.revision});
      if(token!==generation||!dialog.open)return;
      preview=result;
      showPage((result.positions[selected+1]||1)-1,selected>0);
      status('已保存 · PDF 与预览一致，Word 分页可能不同');
    }catch(e){
      if(token===generation){
        status(e.message,true);
        el('empty').textContent='预览未生成，点此重试';
      }
    }finally{
      rendering=false;
      if(rerender){rerender=false;schedule(50)}
    }
  }
  function draw(){
    if(!dialog.open)return;
    const items=basket.items;
    selected=Math.max(0,Math.min(selected,items.length-1));
    el('count').textContent=items.length+' / 200 题 · '+(basket.teacher?'题目、答案与解析':'仅题目与作答空间');
    el('title').value=basket.title;
    el('source').checked=basket.showSource;
    for(const b of dialog.querySelectorAll('[data-edition]'))b.setAttribute('aria-pressed',String((b.dataset.edition==='teacher')===basket.teacher));
    el('index').innerHTML=items.map((q,i)=>`<button draggable="true" data-index="${i}" aria-label="定位第 ${i+1} 题" aria-current="${i===selected}">⠿　${i+1}</button>`).join('');
    el('items').innerHTML=items.map((q,i)=>`<section class="bk-item" data-id="${i}">
      <div><strong>第 ${i+1} 题</strong><small data-position></small><button data-action="remove">移除</button></div>
      <p></p><div>
      <button data-action="up" ${i===0?'disabled':''}>上移</button><button data-action="down" ${i===items.length-1?'disabled':''}>下移</button>
      <label>留白 <input type="number" min="0" max="30" aria-label="第 ${i+1} 题留白行数" value="${q[field()]}"> 行</label></div>
      </section>`).join('');
    el('items').querySelectorAll('p').forEach((p,i)=>{p.textContent=items[i].excerpt||'题图或公式题'});
  }
  function change(redraw=true){
    if(redraw)draw();
    const ticket=epoch;
    const snapshot=JSON.stringify({title:basket.title,teacher:basket.teacher,showSource:basket.showSource,
      items:basket.items.map(({id,studentLines,teacherLines})=>({id,studentLines,teacherLines}))});
    saving++;
    buttons();
    status('正在保存…');
    schedule();
    pending=pending.then(async()=>{
      if(ticket!==epoch)return;
      const saved=await post('',{...JSON.parse(snapshot),revision:basket.revision});
      basket.revision=saved.revision;
      if(saving===1)basket=saved;
    }).catch(async error=>{
      // Never write a stale tab's changes over another teacher session.
      epoch++;generation++;clearTimeout(timer);
      try{await load();draw()}catch{basket=null;dialog.close()}
      alert(error.message);
      if(basket)schedule();
    }).finally(()=>{saving--;buttons()});
  }
  list.addEventListener('click',e=>{
    const b=e.target.closest('[data-basket]');
    if(!b||!basket)return;
    const id=b.dataset.basket, i=basket.items.findIndex(q=>q.id===id);
    if(i>=0)basket.items.splice(i,1);
    else if(basket.items.length>=200){alert('每份资料最多 200 题，请先导出或移除部分题目。');return}
    else basket.items.push({id,studentLines:3,teacherLines:0});
    change();
  });
  open.onclick=async()=>{
    open.disabled=true;
    try{
      await pending;await load();
      selected=0;
      dialog.showModal();
      el('all').value=basket.teacher?0:3;
      draw();schedule(0);
    }catch(e){alert(e.message)}finally{open.disabled=false}
  };
  dialog.onclose=()=>{clearTimeout(timer);generation++;preview=null;image.removeAttribute('src')};
  dialog.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>dialog.close());
  dialog.querySelectorAll('[data-edition]').forEach(b=>b.onclick=()=>{
    const teacher=b.dataset.edition==='teacher';
    if(basket.teacher===teacher)return;
    basket.teacher=teacher;
    el('all').value=teacher?0:3;
    change();
  });
  el('source').onchange=e=>{basket.showSource=e.target.checked;change(false)};
  el('title').onchange=e=>{
    const title=e.target.value.trim();
    if(!title||title===basket.title){e.target.value=basket.title;return}
    e.target.value=basket.title=title;change(false);
  };
  let titleTimer;
  el('title').oninput=e=>{
    clearTimeout(titleTimer);
    if(!e.isComposing)titleTimer=setTimeout(()=>{
      if(dialog.open&&el('title').value.trim()!==basket.title)el('title').dispatchEvent(new Event('change'));
    },600);
  };
  el('title').onkeydown=e=>{if(!e.isComposing&&e.key==='Enter')e.target.blur()};
  function lines(input){
    if(!input.value||!input.checkValidity()){input.reportValidity();return null}
    return Number(input.value);
  }
  el('apply').onclick=()=>{
    const value=lines(el('all'));if(value===null)return;
    basket.items.forEach(item=>item[field()]=value);change();
  };
  el('items').onchange=e=>{
    const i=Number(e.target.closest('section').dataset.id);
    const value=lines(e.target);
    if(value===null){e.target.value=basket.items[i][field()];return}
    selected=i;basket.items[i][field()]=value;change(false);
  };
  function select(i){
    selected=i;
    for(const b of el('index').children)b.setAttribute('aria-current',String(Number(b.dataset.index)===i));
    el('items').children[i]?.scrollIntoView({block:'nearest'});
    if(preview?.positions[i+1])showPage(preview.positions[i+1]-1,true);
  }
  function move(i,to){
    if(i===to||to<0||to>=basket.items.length)return;
    basket.items.splice(to,0,basket.items.splice(i,1)[0]);
    selected=to;change();select(to);
  }
  el('items').onclick=e=>{
    const b=e.target.closest('button');if(!b)return;
    const i=Number(b.closest('section').dataset.id);
    if(b.dataset.action==='remove'){basket.items.splice(i,1);change()}
    else move(i,i+(b.dataset.action==='up'?-1:1));
  };
  el('index').onclick=e=>{if(e.target.closest('button'))select(Number(e.target.closest('button').dataset.index))};
  el('index').ondragstart=e=>{dragging=Number(e.target.dataset.index);e.dataTransfer.setData('text/plain',String(dragging))};
  el('index').ondragend=()=>{dragging=null};
  el('index').ondragover=e=>e.preventDefault();
  el('index').ondrop=e=>{
    e.preventDefault();
    const b=e.target.closest('button');
    if(b&&dragging!==null)move(dragging,Number(b.dataset.index));
    dragging=null;
  };
  el('clear').onclick=()=>{if(confirm('清空个人题目篮？题库中的原题将保留。')){basket.items=[];change()}};
  el('prev').onclick=()=>showPage(page-1);
  el('next').onclick=()=>showPage(page+1);
  el('empty').onclick=()=>schedule(0);
  el('zoom').onchange=e=>{
    image.style.width=e.target.value==='page'?'auto':e.target.value==='fit'?'100%':e.target.value+'%';
    image.style.maxHeight=e.target.value==='page'?'100%':'none';
  };
  function download(blob,filename){
    const link=document.createElement('a');
    link.href=URL.createObjectURL(blob);link.download=filename;link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),60000);
  }
  el('pdf').onclick=()=>{
    if(preview)download(new Blob([Uint8Array.from(atob(preview.pdf),c=>c.charCodeAt(0))],{type:'application/pdf'}),basket.title+'.pdf');
  };
  el('word').onclick=async()=>{
    downloading=true;buttons();status('正在生成 Word…');
    const filename=basket.title+'.docx';
    try{
      const response=await fetch('/api/basket/docx',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrfToken},
        body:JSON.stringify({revision:basket.revision})});
      if(!response.ok)throw Error((await response.json()).error);
      download(await response.blob(),filename);status('已生成 Word，分页以打开后的文档为准');
    }catch(e){status(e.message,true)}finally{downloading=false;buttons()}
  };
  load().catch(()=>{open.title='点击重试加载题目篮'});
})();
