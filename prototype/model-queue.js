async function showModelQueue(){
  if(me?.role!=='admin')return;
  const state=await api('/api/model-queue');
  let panel=$('queueStatus');
  if(!panel){
    panel=document.createElement('div');
    panel.id='queueStatus';
    panel.style.cssText='margin:12px 0;line-height:1.9;font-size:14px';
    $('uploadTotals').after(panel);
  }
  panel.hidden=!state.enabled;
  if(!state.enabled)return;
  const last=state.latest;
  const stages={page:'逐页识别',index:'答案定位',early:'提前解析',answer:'生成解析',retry:'后台补算'};
  const phases={prepare:'准备',launch:'启动',cli:'等待 CLI 返回',validate:'处理结果',skipped:'跳过',cache:'缓存读取',backoff:'重试等待'};
  const timing=last?Object.entries(last.phases).map(([key,v])=>phases[key]+' '+v.toFixed(2)+' 秒').join(' · '):'';
  const paused=state.paused;
  panel.innerHTML=paused?
    '<strong style="color:#a14324">Codex 额度耗尽，整个队列已暂停。</strong> '+
    (state.canResume?'已保存进度。额度恢复后可继续全部排队任务。 <button id="resumeQueue">继续整个队列</button>':'正在保存已发出的调用结果，请稍候。'):
    '模型调用 '+state.active+' / '+state.limit+' 路 · '+esc(state.reason);
  if(state.running?.length){
    const active=document.createElement('div');
    active.textContent=state.running.map(task=>stages[task.stage]+' '+task.number+' · '+phases[task.phase]+' · '+task.seconds+' 秒').join('　｜　');
    panel.append(active);
  }
  if(last){
    const line=document.createElement('div');
    line.className='muted';
    line.textContent='最近一次 · '+stages[last.stage]+' '+last.number+' · '+(last.outcome==='ok'?'完成':last.outcome==='QuotaExhausted'?'额度耗尽':'异常')+
      ' · 等待并发名额 '+last.wait.toFixed(1)+' 秒 · '+timing;
    panel.append(line);
  }
  const btn=$('resumeQueue');
  if(btn)btn.onclick=async()=>{
    btn.disabled=true;
    try{await api('/api/model-queue/resume',{method:'POST'});await loadUploads()}
    catch(e){alert(e.message);btn.disabled=false}
  };
}
