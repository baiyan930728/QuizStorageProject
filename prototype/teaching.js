'use strict';
const $=id=>document.getElementById(id);
const kinds={general:'通用规则',method:'专项方法',example:'优秀例题',caution:'易错提醒',drawing:'绘图规则'};
const priorities=['可选参考','优先尝试','必须遵守','禁止使用'];
const params=new URLSearchParams(location.search);
if(params.has('new')) $('back').href='/new/';
let data,csrf,current='',editing,timer,older;
const fields=$('edit').elements;
const el=(tag,text,parent)=>{
  const node=document.createElement(tag);
  node.textContent=text;
  if(parent)parent.append(node);
  return node;
};
function button(parent,text,fn){
  const b=el('button',text,parent);
  b.type='button';
  b.onclick=fn;
  return b;
}
const templates={
  general:{
    label:'通用要求',help:'写下希望每道题都遵守的讲解习惯。数学结构、触发词和知识点都留空时，对全部题目生效。',
    title:'讲清算式的含义',text:'先用一句话说明要算什么，再列式。每段只讲一个关键关系，结果带上题目要求的单位。',
    trial:'每盒有 6 支铅笔，4 盒一共有多少支？'
  },
  method:{
    label:'解法要点',help:'写清什么时候用这种方法、具体怎么做，以及哪些情况下不适用。',
    title:'两种溶液混合',keywords:'浓度、盐水',when:'两种溶液直接混合，目标浓度在两者之间',avoid:'存在蒸发或溶质变化',exclude:'蒸发',
    text:'可用浓度三角求质量比，注意浓度差与质量反向对应，再用溶质总量检验。',
    trial:'将浓度为 10% 和 30% 的盐水混合成 15% 的盐水，两种盐水的质量比是多少？'
  },
  example:{
    label:'示范解析',help:'给出一道完整例题和可借鉴的推导。也可以在题库点击「设为优秀样例」带入原题。',
    title:'鸡兔同笼的假设法',keywords:'鸡兔、鸡和兔',when:'已知鸡兔总数和脚的总数',
    stem:'鸡兔同笼，共有 10 只，合计 28 只脚。鸡和兔各有多少只？',
    text:'假设全是鸡，就有 10 × 2 = 20 只脚，比实际少 8 只。每把一只鸡换成一只兔，就多 2 只脚。所以兔有 8 ÷ 2 = 4 只，鸡有 10 − 4 = 6 只。',
    trial:'鸡和兔共有 15 只，合计 42 只脚，兔有几只？'
  },
  caution:{
    label:'易错点与检查方法',help:'指出容易遗漏的条件，再写一个具体的检查动作。',
    title:'植树先看两端',keywords:'植树、栽树',exclude:'环形',when:'沿直线等距植树',
    text:'先算间隔数，再看两端是否栽树。两端都栽时加 1，只栽一端时不变，两端都不栽时减 1。',
    trial:'长 60 米的小路一侧每隔 5 米栽树，两端都不栽，共栽几棵？'
  },
  drawing:{
    label:'画法与标注要求',help:'说明需要画什么图、补哪条辅助线、标哪些点，以及图如何帮助推理。',
    title:'梯形分成两个三角形',keywords:'梯形',when:'需要利用同高三角形比较面积',
    text:'若原题无图，先按条件画梯形。沿用题中点名，连接一条对角线，标出两条平行底边和公共高，说明两个三角形的面积比为什么等于底边之比。',
    trial:'梯形 ABCD 中 AB 平行于 CD，AB 长 3 厘米，CD 长 5 厘米。连接 AC，三角形 ABC 与 ACD 的面积比是多少？'
  }
};
function fillExample(kind){
  edit({...templates[kind],kind,enabled:false});
}
function guideExample(kind){
  const t=templates[kind];
  $('exampleKind').value=kind;
  $('exampleTitle').textContent=t.title;
  $('exampleFields').replaceChildren();
  for(const [key,label] of Object.entries({stem:'例题题干',text:t.label,when:'适用条件',avoid:'不适用情况',keywords:'触发词',exclude:'排除词'})){
    if(!t[key])continue;
    el('dt',label,$('exampleFields'));
    el('dd',t[key],$('exampleFields'));
  }
  $('exampleSteps').textContent='示例默认停用。保存后到「匹配预览」选择「另试用 · '+t.title+'」，输入下面的题干。';
  $('exampleTrial').textContent=t.trial;
  $('exampleCheck').textContent=({method:'再试「盐水蒸发后浓度如何变化？」应跳过。',example:'请用另一道题测试，系统会跳过例题自身。',general:'不限制知识点时，换一道题也应匹配。',caution:'含有「环形」的题会跳过。',drawing:'预览只检查匹配，实际生成解析时才会尝试绘图。'})[kind]+'确认后回教研库点击「启用」。';
}
for(const [k,v] of Object.entries(kinds))$('exampleKind').add(new Option(v,k));
$('exampleKind').onchange=()=>guideExample($('exampleKind').value);
guideExample('method');
$('guideToggle').onclick=()=>{
  const toggle=$('guideToggle');
  $('guide').hidden=!$('guide').hidden;
  toggle.setAttribute('aria-expanded',String(!$('guide').hidden));
  toggle.textContent=$('guide').hidden?'使用说明':'收起说明';
};
function notify(text){
  const notice=$('notice');
  (document.querySelector('dialog[open]')||document.body).append(notice);
  notice.textContent=text;notice.hidden=false;
  clearTimeout(timer);timer=setTimeout(()=>notice.hidden=true,4500);
}
window.addEventListener('unhandledrejection',e=>notify(e.reason.message));
async function api(path,body){
  const res=await fetch('/api/'+path,body?{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(body)}:{});
  if(res.status===401)location.href='/index.html';
  const obj=await res.json();
  if(!res.ok)throw Error(obj.error||'请求失败');
  return obj;
}
async function reload(){
  data=await api('teaching');
  render();
}
function render(){
  const {items,tags,settings:s}=data;
  const picker=$('testItem'), prev=picker.value;
  picker.replaceChildren(new Option('当前已启用内容',''));
  for(const item of items){
    if(!item.enabled||!s.enabled||!s[item.kind])picker.add(new Option('另试用 · '+item.title,item.id));
  }
  picker.value=prev;
  if(picker.selectedIndex<0)picker.selectedIndex=0;
  const count=items.filter(i=>i.enabled&&s[i.kind]&&s.enabled).length;
  $('status').textContent=s.enabled?'已启用 '+count+' 条 · 每次最多 '+s.budget+' 字 · 仅匹配时附加参考':'原始解题模式 · 所有教研内容已暂停';
  $('kinds').replaceChildren();
  for(const [k,name] of Object.entries({'':'全部内容',...kinds})){
    const b=button($('kinds'),name,()=>{current=k;guideExample(k||"method");render()});
    el('span',items.filter(i=>!k||i.kind===k).length,b);
    if(current===k)b.className='active';
  }
  $('heading').textContent=kinds[current]||'全部内容';
  $('categoryHelp').textContent=current?templates[current].help:'按用途选择左侧分类，查看对应的填写示例。';
  $('create').textContent='＋ 新增'+(kinds[current]||'教研内容');
  const panel=$('items');panel.replaceChildren();
  const query=$('search').value.trim().toLowerCase();
  for(const i of items){
    const labels=tags.flatMap(t=>t.children.filter(c=>i.tagIds.includes(c.id)).map(c=>c.name));
    if(i.structure)labels.unshift('仅限 '+data.structures[i.structure]);
    if((current&&current!==i.kind)||![i.title,i.text,i.stem,i.keywords,...labels].join(' ').toLowerCase().includes(query))continue;
    const a=el('article','',panel), row=el('div','',a);row.className='row';
    el('strong',i.title,row);
    el('small',[kinds[i.kind],priorities[i.priority],i.enabled?(s.enabled&&s[i.kind]?'已启用':'全局暂停'):'已停用'].join(' · '),row);
    el('p',i.text.slice(0,180)+(i.text.length>180?'…':''),a);
    const bar=el('div','',a);bar.className='row';
    el('small',[...labels,i.keywords].filter(Boolean).join(' / ')||'全部题目',bar);
    const actions=el('div','',bar);actions.className='actions';
    button(actions,'编辑',()=>edit(i));
    button(actions,i.enabled?'停用':'启用',async()=>{await api('teaching',{...i,enabled:!i.enabled});await reload()});
  }
  if(!panel.childElementCount){
    const blank=el('article','',panel);blank.className='empty';
    const k=current||'method', t=templates[k];
    if(query){
      el('strong','没有匹配内容',blank);
      button(blank,'清除搜索',()=>{$('search').value='';render()});
      return;
    }
    el('strong','示例 · '+t.title,blank);
    if(t.stem)el('p',t.stem,blank);
    el('p',t.text,blank);
    button(blank,'试写'+kinds[k],()=>fillExample(k));
  }
}
function updateKind(){
  const k=fields.kind.value;
  const t=templates[k];
  $('hint').textContent=editing.sourceId?'请核对公式并补充图形条件，原题不会改变。':t.help;
  $('caption').textContent=(editing.id?'编辑':'新增')+kinds[k];
  $('contentLabel').textContent=t.label;
  $('whenLabel').textContent=k==='method'?'适用条件（必填）':'适用条件（选填）';
  fields.title.placeholder=t.title;
  fields.text.placeholder=t.text;
  fields.stem.placeholder=t.stem||'';
  fields.keywords.placeholder=t.keywords||'留空可适用于全部题目';
  $('sample').hidden=k!=='example';
  fields.stem.required=k==='example';
  fields.when.required=k==='method';
}
function structureHint(){
  $('structureHint').textContent=fields.structure.value
    ?'仅在识别到该结构时触发。触发词和知识点可以留空，填写后只影响排序。'
    :'触发词或关联知识点命中任一项即可。';
}
function tagLabel(){
  $('tagLabel').textContent='关联二级知识点 · '+([...document.querySelectorAll('#tags input:checked')].map(t=>t.parentElement.textContent).join('、')||'未选择');
}
function edit(i={}){
  editing=i;
  $('edit').reset();
  for(const key of ['title','text','keywords','exclude','when','avoid','stem'])fields[key].value=i[key]||'';
  fields.structure.value=i.structure||'';
  structureHint();
  fields.kind.value=i.kind||current||'method';
  fields.kind.disabled=!!i.sourceId;
  fields.priority.value=i.priority??1;
  fields.enabled.checked=i.enabled??true;
  $('tags').replaceChildren();
  for(const group of data.tags){
    const box=el('div','',$('tags'));
    el('small',group.name+' ',box);
    for(const tag of group.children){
      const label=el('label',tag.name,box);
      const cb=document.createElement('input');cb.type='checkbox';cb.value=tag.id;cb.checked=i.tagIds?.includes(tag.id)||false;
      label.prepend(cb);
    }
  }
  $('edit').querySelector('details').open=false;
  tagLabel();updateKind();$('editor').showModal();
}
$('tagSearch').oninput=e=>{
  for(const label of document.querySelectorAll('#tags label'))label.hidden=!label.textContent.includes(e.target.value.trim());
};
$('tags').onchange=tagLabel;
$('edit').onsubmit=async e=>{
  e.preventDefault();
  const body={...Object.fromEntries(new FormData($('edit'))),kind:fields.kind.value,priority:+fields.priority.value,enabled:fields.enabled.checked,
    tagIds:[...document.querySelectorAll('#tags input:checked')].map(t=>+t.value),id:editing.id||0,version:editing.version||0,sourceId:editing.sourceId||''};
  await api('teaching',body);
  $('editor').close();current=body.kind;guideExample(current);$('search').value='';pane('library');await reload();notify('已保存');
};
function show(parent,detail){
  el('p',detail.enabled?'匹配 '+detail.matches.length+' 条 · '+Array.from(detail.context).length+' 字':'原始解题模式',parent);
  if(detail.structures?.length)el('p','识别到的数学结构 · '+detail.structures.join('、'),parent);
  for(const item of detail.matches)el('p',item.title+' · v'+item.version+' · '+item.reasons.join(' / '),parent);
  if(detail.skipped.length)el('p','因冲突、同名、数量或字数限制已跳过 '+detail.skipped.join('、'),parent);
  if(detail.context)el('pre',detail.context,parent);
}
let latest=0;
$('testItem').onchange=()=>{latest++;$('result').textContent='请重新选择题目或点击查看匹配结果。'};
async function preview(body,label){
  const id=++latest;
  const trial=$('testItem').selectedOptions[0];
  if(trial.value){
    body.trialId=+trial.value;
    label+=' · '+trial.textContent+'（仅本次预览）';
  }
  const detail=await api('teaching/preview',body);
  if(id!==latest)return;
  $('result').replaceChildren();
  el('h2','匹配结果',$('result'));
  el('small',label,$('result'));show($('result'),detail);
}
$('trial').onsubmit=e=>{e.preventDefault();preview({stem:$('stem').value},'手动输入 · 按题干推测知识点')};
$('find').onsubmit=async e=>{
  e.preventDefault();
  const list=await api('question-page?page_size=10&q='+encodeURIComponent($('query').value.trim()));
  $('choices').replaceChildren();
  for(const q of list.items.filter(q=>q.status==='已入库')){
    const label=q.source+' · '+q.stemHtml.replace(/<[^>]+>/g,'').slice(0,85);
    button($('choices'),label,()=>preview({id:q.id},label));
  }
  if(!$('choices').childElementCount)$('choices').textContent='未找到已入库题目';
};
async function historyPage(before){
  const logs=$('logs');
  const rows=await api('teaching?history=1'+(before?'&before='+before:''));
  if(!before)logs.replaceChildren();
  for(const r of rows){
    const d=el('details','',el('article','',logs));
    el('summary',[new Date(r.time).toLocaleString(),r.filename,r.stage,'题号 '+r.number,'匹配 '+r.detail.matches.length+' 条'].join(' · '),d);
    show(d,r.detail);
  }
  if(!logs.childElementCount)el('p','暂无记录。启用教研内容后，新发起的解析请求会显示在这里。',logs);
  older=rows.at(-1)?.id;$('more').hidden=rows.length<40;
}
function pane(id){
  for(const b of document.querySelectorAll('nav button')){
    $(b.dataset.pane).hidden=b.dataset.pane!==id;
    b.classList.toggle('active',b.dataset.pane===id);
  }
  if(id==='history')historyPage();
}
$('more').onclick=()=>historyPage(older);
$('settings').onclick=()=>{
  $('switches').replaceChildren();
  for(const [k,v] of Object.entries({enabled:'启用教研参考',...kinds,log:'记录调用内容'})){
    const l=el('label',' '+v,$('switches')),cb=document.createElement('input');
    cb.type='checkbox';cb.name=k;cb.checked=data.settings[k];l.prepend(cb);
  }
  $('prefs').elements.budget.value=data.settings.budget;
  $('options').showModal();
};
async function prefs(changes){
  await api('teaching',{...data.settings,...changes,action:'settings'});
  $('options').close();await reload();notify('已更新调用设置');
}
$('off').onclick=()=>prefs({enabled:false});
$('prefs').onsubmit=e=>{
  e.preventDefault();
  const changes={budget:+$('prefs').elements.budget.value};
  for(const cb of document.querySelectorAll('#switches input'))changes[cb.name]=cb.checked;
  prefs(changes);
};
async function start(){
  csrf=(await api('me')).csrfToken;
  await reload();
  for(const [k,v] of Object.entries(kinds))fields.kind.add(new Option(v,k));
  priorities.forEach((v,i)=>fields.priority.add(new Option(v,i)));
  for(const [key,label] of Object.entries(data.structures||{}))fields.structure.add(new Option(label,key));
  fields.structure.onchange=structureHint;
  fields.kind.onchange=updateKind;
  $('tryExample').onclick=()=>fillExample($('exampleKind').value);
  $('tryExample').disabled=false;
  for(const b of document.querySelectorAll('[data-close]'))b.onclick=()=>b.closest('dialog').close();
  for(const b of document.querySelectorAll('nav button'))b.onclick=()=>pane(b.dataset.pane);
  $('search').oninput=render;$('create').onclick=()=>edit();
  pane('library');
  const id=params.get('source');
  if(id){
    const existing=data.items.find(i=>i.sourceId===id);
    if(existing)edit(existing);
    else {
      const q=await api('teaching?source='+encodeURIComponent(id));
      edit({kind:'example',sourceId:q.id,title:(q.source+' · '+q.stem).slice(0,32),stem:q.stem,text:q.text,tagIds:q.tagIds});
    }
  }
}
start().catch(e=>{$('status').textContent=e.message});
