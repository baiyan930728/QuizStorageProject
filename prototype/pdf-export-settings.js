/* Export naming and numbering. Recognition, draft editing and solution generation are independent. */
class PdfExportSettings {
  constructor(api, onSaved) {
    this.api=api; this.onSaved=onSaved; this.upload=null; this.dirty=false;
    this.panel=document.createElement('section');this.panel.className='pdf-export-settings';
    this.panel.setAttribute('aria-label','答案解析 PDF 设置');
    this.panel.innerHTML='<div class="pdf-name-fields"><label>下载文件名<input data-pdf-name maxlength="180" type="text"></label><label>PDF 首行标题<input data-pdf-title maxlength="200" type="text"></label><label>题号<select data-pdf-numbering><option value="none">不显示题号</option><option value="original">保留原题号</option><option value="sequence">连续编号</option></select></label><label data-pdf-first hidden>起始题号<input data-pdf-start type="number" min="1" max="9999"></label></div><p class="muted">保留原题号时，没有记录原编号的题目将不标号。</p><div class="actions"><button type="button" data-pdf-save>保存 PDF 设置</button><button type="button" data-pdf-reset>恢复默认</button><span class="muted" data-pdf-message aria-live="polite">文件名与首行标题可分别修改，不影响试卷批次名称。</span></div>';
    document.getElementById('drafts').before(this.panel);
    this.name=this.panel.querySelector('[data-pdf-name]');this.title=this.panel.querySelector('[data-pdf-title]');
    this.numbering=this.panel.querySelector('[data-pdf-numbering]');
    this.start=this.panel.querySelector('[data-pdf-start]');
    this.numbering.onchange=()=>{this.panel.querySelector('[data-pdf-first]').hidden=this.numbering.value!=='sequence'};
    this.message=this.panel.querySelector('[data-pdf-message]');this.saveButton=this.panel.querySelector('[data-pdf-save]');
    this.resetButton=this.panel.querySelector('[data-pdf-reset]');
    this.panel.addEventListener('input',()=>{this.dirty=true;this.message.textContent='设置未保存；点击保存，或生成 PDF 时一并保存。'});
    this.resetButton.onclick=()=>{this.fill(this.defaults(this.upload));this.dirty=true;this.message.textContent='已恢复默认，保存或生成 PDF 后生效。'};
    this.saveButton.onclick=async()=>{
      if(!this.upload)return;
      const id=this.upload.id,values=this.values();this.saveButton.disabled=true;
      try{const updated=await this.api('/api/uploads/'+id,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify(values)});
        this.onSaved(updated);
        if(this.upload?.id===id){this.upload=updated;this.fill(updated.pdfOptions);this.message.textContent='设置已保存。已有 PDF 需重新生成后更新排版。'}
      }catch(e){if(this.upload?.id===id)this.message.textContent=e.message}
      finally{this.saveButton.disabled=false}
    };
  }
  defaults(upload){const stem=upload.filename.replace(/\.[^.]+$/,'');return {pdfNumbering:upload.mode==='content_only'?'none':'original',pdfFilename:stem+(stem.endsWith('解析')?'':'解析')+'.pdf',pdfTitle:stem.endsWith('答案与解析')?stem:stem+'答案与解析'}}
  values(){return {pdfNumbering:this.numbering.value,pdfStart:this.numbering.value==="sequence"?Number(this.start.value):1,pdfFilename:this.name.value,pdfTitle:this.title.value}}
  fill(values){this.numbering.value=values.pdfNumbering||this.defaults(this.upload).pdfNumbering;this.start.value=values.pdfStart||1;this.numbering.onchange();this.name.value=values.pdfFilename;this.title.value=values.pdfTitle;this.dirty=false}
  open(upload,admin){const changed=this.upload?.id!==upload.id;this.upload=upload;if(changed||!this.dirty){this.fill(upload.pdfOptions||this.defaults(upload));this.message.textContent='文件名与首行标题可分别修改，不影响试卷批次名称。'}this.start.disabled=this.numbering.disabled=this.name.readOnly=this.title.readOnly=!admin;this.saveButton.hidden=this.resetButton.hidden=!admin}
  generated(id,result){if(this.upload?.id===id){this.fill(result);this.message.textContent='文件名、标题和题号设置已保存，并用于本次生成的 PDF。'}}
}
