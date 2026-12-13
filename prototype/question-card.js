/* Shared bank and draft presentation; original question data stays intact. */
window.questionSolution = function(answer, analysis, tags, original) {
  return `<div class="question-solution"><div class="solution-row"><span class="solution-label">答案</span><div class="solution-value">${answer||'待生成'}</div></div><div class="solution-row analysis-row"><span class="solution-label">解析</span><div class="solution-value"><div class="analysis-placeholder" hidden>解析已收起</div><div class="analysis-content">${analysis||'待生成'}</div></div><button type="button" class="analysis-toggle" hidden aria-expanded="false">展开解析</button></div><div class="solution-row"><span class="solution-label">知识点</span><div class="solution-value knowledge-tags">${tags||'待标注'}</div></div><div class="solution-row"><span class="solution-label">原卷位置</span><details class="original-location"><summary>展开原卷核对</summary>${original||'暂无原卷图像'}</details></div></div>`;
};
window.refreshQuestionSolutions = function(root=document) {
  root.querySelectorAll('.analysis-row').forEach(row=>{
    if(row.dataset.lazy==='true')return; // The paged bank loads this analysis on demand.
    const body=row.querySelector('.analysis-content'), button=row.querySelector('.analysis-toggle');
    const placeholder=row.querySelector('.analysis-placeholder');
    const wasCollapsed=row.classList.contains('analysis-collapsed');
    row.classList.remove('analysis-collapsed');
    const lineHeight=parseFloat(getComputedStyle(body).lineHeight)||30;
    const multiline=body.getBoundingClientRect().height>lineHeight*1.5;
    button.hidden=!multiline;
    const collapsed=multiline&&(row.dataset.measured!=='true'||wasCollapsed);
    row.classList.toggle('analysis-collapsed',collapsed);
    placeholder.hidden=!collapsed;
    button.textContent=collapsed?'展开解析':'收起解析';
    button.setAttribute('aria-expanded',String(!collapsed));
    row.dataset.measured='true';
    button.onclick=()=>{
      const next=!row.classList.contains('analysis-collapsed');
      row.classList.toggle('analysis-collapsed',next);placeholder.hidden=!next;
      button.textContent=next?'展开解析':'收起解析';button.setAttribute('aria-expanded',String(!next));
    };
  });
};
let solutionResize;
window.addEventListener('resize',()=>{clearTimeout(solutionResize);solutionResize=setTimeout(()=>refreshQuestionSolutions(),120)});
document.fonts.ready.then(()=>refreshQuestionSolutions());
