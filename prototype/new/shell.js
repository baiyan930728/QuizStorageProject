// Isolated presentation shell. Authentication, API calls and task handlers stay in the page.
(() => {
  const page = document.body.dataset.page;
  const icons = {
    bank: '<rect x="4" y="3" width="16" height="18" rx="3"/><path d="M8 8h8M8 12h8M8 16h4"/>',
    upload: '<path d="M12 16V3m-5 5 5-5 5 5M4 15v5a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5"/>',
    users: '<circle cx="9" cy="8" r="3"/><path d="M3 21v-3a6 6 0 0 1 12 0v3m1-16a3 3 0 0 1 0 6m2 4a5 5 0 0 1 3 5"/>',
    arrow: '<path d="M15 5 8 12l7 7"/>'
  };
  const icon = name => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[name]}</svg>`;
  if (page === 'login') { document.querySelector('.hero p').textContent='题目、解析与教学判断，在这里连接。'; return; }
  const title = {index: '真题题库', upload: '资料上传', users: '权限管理'}[page];
  const main = document.querySelector('main.wrap');
  main.id = 'workspace';
  main.classList.add('new-main');
  const aside = document.createElement('aside');
  aside.className = 'new-sidebar';
  aside.innerHTML = `<a class="new-brand" href="/new/"><span class="new-mark" aria-hidden="true">熊</span><span>熊家学情<small>教师工作空间</small></span></a><div class="new-nav-label">工作空间</div><nav aria-label="新版主导航"><a class="${page === 'index' ? 'selected' : ''}" ${page === 'index' ? 'aria-current="page"' : ''} href="/new/">${icon('bank')}<span>真题题库</span></a><a class="${page === 'upload' ? 'selected' : ''}" ${page === 'upload' ? 'aria-current="page"' : ''} href="/new/upload.html">${icon('upload')}<span>资料上传</span></a><a id="newTeachNav" href="/teaching.html?new=1" hidden>${icon('bank')}<span>AI 教研中心</span></a><a id="newAdminNav" class="${page === 'users' ? 'selected' : ''}" ${page === 'users' ? 'aria-current="page"' : ''} href="/new/users.html" hidden>${icon('users')}<span>权限管理</span></a></nav><div class="new-sidebar-bottom"><span class="new-edition">熊家学情 · 新版</span><a href="/题库管理.html">${icon('arrow')}<span>返回经典版</span></a></div>`;
  document.body.prepend(aside);
  aside.querySelectorAll('a').forEach(link => {
    link.setAttribute('aria-label', link.textContent.trim());
    link.title = link.textContent.trim();
  });
  const skip = document.createElement('a');
  skip.href = '#workspace'; skip.className = 'new-skip'; skip.textContent = '跳至主要内容';
  document.body.prepend(skip);
  const top = document.createElement('header'); top.className = 'new-topbar';
  top.innerHTML = `<span class="new-breadcrumb">工作空间 <span>/</span> ${title}</span><span class="new-session" id="newSession">正在连接</span>`;
  main.prepend(top);
  if (page === 'index') {
    main.classList.add('bank-main');
    const [intro, filters, tags, list] = main.querySelectorAll(':scope > section.card');
    intro.classList.add('new-pagehead');
    intro.querySelector('p.muted').textContent = '沿知识脉络检索，让每一道题找到它的位置。';
    const layout = document.createElement('div'); layout.className = 'bank-content-layout';
    const results = document.createElement('div'); results.className = 'bank-results';
    main.insertBefore(layout, filters); layout.append(tags, results); results.append(filters, list);
    tags.classList.add('bank-type-directory'); tags.querySelector('h2').textContent = '知识点目录';
    filters.classList.add('new-filter-card');
    const search = document.getElementById('search'), batch = document.getElementById('batch');
    const searchbar = document.createElement('div'); searchbar.className = 'new-searchbar';
    results.prepend(searchbar); searchbar.append(search, batch, document.getElementById('reload'));
    search.setAttribute('aria-label', '搜索题干、来源或知识点'); batch.setAttribute('aria-label', '筛选考试批次');
    document.getElementById('list').setAttribute('aria-label', '题目列表');
    document.getElementById('adminLink').hidden = true;
  } else {
    main.querySelector(':scope > section.card')?.classList.add('new-pagehead');
    if (page === 'upload') main.querySelector('.new-pagehead>p.muted').textContent = '上传试卷与参考答案，生成、审核并入库。题干以题目卷为准，优先沿用可辨认的原解析思路。';
  }
  const hero = main.querySelector('.new-pagehead');
  const kicker = document.createElement('div'); kicker.className = 'tech-kicker';
  kicker.textContent = {index:'QUESTION LIBRARY',upload:'DOCUMENT WORKFLOW',users:'ACCESS CONTROL'}[page];
  hero.prepend(kicker);
  const visual = document.createElement('div'); visual.className = 'tech-visual'; visual.setAttribute('aria-hidden','true');
  visual.innerHTML = `<svg viewBox="0 0 480 260" fill="none"><defs><radialGradient id="orb-glow"><stop stop-color="#3b9fc8" stop-opacity=".25"/><stop offset="1" stop-color="#152c46" stop-opacity="0"/></radialGradient><linearGradient id="orb-line" x1="100" y1="20" x2="390" y2="230"><stop stop-color="#90ffeb"/><stop offset="1" stop-color="#4c73ef"/></linearGradient></defs><ellipse cx="260" cy="135" rx="210" ry="130" fill="url(#orb-glow)"/><g stroke="#6c9cba" stroke-opacity=".2"><ellipse cx="270" cy="132" rx="163" ry="66" transform="rotate(-24 270 132)"/><ellipse cx="270" cy="132" rx="163" ry="66" transform="rotate(36 270 132)"/><path d="M50 210H445M100 235V25M420 235V25" stroke-dasharray="3 6"/></g><path d="m272 27-119 131 109 79 116-124Z" fill="#60dce3" fill-opacity=".035" stroke="url(#orb-line)" stroke-width="1.4"/><path d="m272 27-10 210m-109-79 225-45M272 27l48 138-58 72m58-72-167-7m167 7 58-52" stroke="url(#orb-line)" stroke-opacity=".65"/><g fill="#c4fff4"><circle cx="272" cy="27" r="3"/><circle cx="153" cy="158" r="3"/><circle cx="262" cy="237" r="3"/><circle cx="378" cy="113" r="3"/><circle cx="320" cy="165" r="3"/></g><g fill="#91b7ca" font-family="Georgia,serif" font-size="12" font-style="italic"><text x="280" y="22">A</text><text x="135" y="157">B</text><text x="261" y="256">C</text><text x="387" y="111">D</text></g></svg>`;
  hero.append(visual);
  if (page === 'index') {
    const metrics = document.createElement('div'); metrics.className='tech-metrics';
    metrics.innerHTML='<div><span>已入库题目</span><strong id="metricQuestions">—</strong></div><div><span>知识分类</span><strong id="metricCategories">—</strong></div><div><span>来源标签</span><strong id="metricSources">—</strong></div>';
    hero.append(metrics);
    const updateMetrics=()=>{document.getElementById('metricQuestions').textContent=rows.length.toLocaleString('zh-CN');document.getElementById('metricCategories').textContent=tagTree.length.toString().padStart(2,'0');document.getElementById('metricSources').textContent=sourceLabels.length.toString().padStart(2,'0')};
    new MutationObserver(updateMetrics).observe(document.getElementById('state'),{childList:true,subtree:true});updateMetrics();
  }
  if (page === 'upload') {
    const steps=document.createElement('div');steps.className='tech-workflow';
    steps.innerHTML='<span><b>01</b>上传资料</span><i></i><span><b>02</b>识别与解析</span><i></i><span><b>03</b>审核入库</span>';
    hero.append(steps);
  }
  // Reuse the existing authenticated API;
  // No writes and no additional model requests.
  fetch('/api/me', {credentials: 'same-origin'}).then(r => r.ok ? r.json() : null).then(me => {
    if (!me) return;
    document.getElementById('newSession').textContent = `${me.username} · ${me.role === 'admin' ? '管理员' : '教师'}`;
    document.getElementById('newTeachNav').hidden = me.role !== 'admin';
    document.getElementById('newAdminNav').hidden = me.role !== 'admin';
  }).catch(() => { document.getElementById('newSession').textContent = '连接暂不可用'; });
})();
