(() => {
  const storageKey = 'yy1-import-review-v2';
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(storageKey) || '{}'); } catch (_) {}
  let sourceTags = ['YY'];
  try { sourceTags = [...new Set(['YY', ...JSON.parse(localStorage.getItem('yy1-source-tags-v1') || '[]')])]; } catch (_) {}
  const difficulties = ['待评估', '易', '较易', '中档', '较难', '难'];
  const cards = [...document.querySelectorAll('#questions .q')];
  const knowledge = window.olympiadKnowledge || [];
  const solutions = window.yy1Solutions || {};
  const suggestions = document.createElement('datalist');
  suggestions.id = 'knowledge-topics';
  knowledge.forEach(group => group.topics.forEach(topic => {
    const option = document.createElement('option');
    option.value = `${group.group} · ${topic}`;
    suggestions.append(option);
  }));
  document.body.append(suggestions);
  const sourceSuggestions = document.createElement('datalist');
  sourceSuggestions.id = 'source-tags';
  function renderSourceOptions() {
    sourceSuggestions.replaceChildren();
    sourceTags.forEach(tag => {
      const option = document.createElement('option');
      option.value = tag;
      sourceSuggestions.append(option);
    });
  }
  renderSourceOptions();
  document.body.append(sourceSuggestions);
  const header = document.querySelector('.head');
  let sourceSummary;
  if (header) {
    const count = document.createElement('p');
    count.className = 'knowledge-count';
    count.textContent = `已初始化 ${knowledge.length} 个模块、${knowledge.reduce((n, g) => n + g.topics.length, 0)} 个知识点。分类可在每道题入库前修改。`;
    header.append(count);
    sourceSummary = document.createElement('p');
    sourceSummary.className = 'knowledge-count';
    header.append(sourceSummary);
  }

  function persist() {
    localStorage.setItem(storageKey, JSON.stringify(saved));
    localStorage.setItem('yy1-source-tags-v1', JSON.stringify(sourceTags));
    if (sourceSummary) sourceSummary.textContent = `已有来源标签：${sourceTags.join('、')}`;
  }
  if (sourceSummary) sourceSummary.textContent = `已有来源标签：${sourceTags.join('、')}`;

  cards.forEach((card, index) => {
    const item = items[index];
    const number = item[0];
    const current = saved[number] || { category: item[2], difficulty: '待评估', source: 'YY', status: '待审核' };
    const oldActions = card.querySelector('.actions');
    if (oldActions) oldActions.remove();
    const solution = solutions[number];
    if (solution) {
      const panel = document.createElement('section');
      panel.className = `solution${solution.review ? ' review' : ''}`;
      const heading = document.createElement('h4');
      heading.textContent = 'AI 生成答案与解析';
      const method = document.createElement('p');
      method.className = 'solution-status';
      method.textContent = `解法：${window.yy1MethodTags?.[number] || '按题意分步求解'}`;
      const answer = document.createElement('p');
      answer.innerHTML = `<b>答案：</b>${solution.answer}`;
      panel.append(heading, method, answer);
      solution.steps.forEach(([description, expression]) => {
        const line = document.createElement('p');
        line.innerHTML = `${description}${expression ? `　${expression}` : ''}`;
        panel.append(line);
      });
      const review = document.createElement('div');
      review.className = 'solution-status';
      review.textContent = solution.review ? `需人工复核：${solution.reviewReason}` : '待教师审核后作为标准答案';
      panel.append(review);
      card.insertBefore(panel, card.querySelector('details'));
    }

    const controls = document.createElement('div');
    controls.className = 'entry-controls';
    const categoryLabel = document.createElement('label');
    categoryLabel.textContent = '分类';
    const category = document.createElement('input');
    category.value = current.category || item[2];
    category.placeholder = '例如：几何模块 · 面积比';
    category.setAttribute('aria-label', `第${number}题分类`);
    category.setAttribute('list', 'knowledge-topics');
    categoryLabel.append(category);

    const sourceLabel = document.createElement('label');
    sourceLabel.textContent = '来源';
    const source = document.createElement('input');
    source.value = current.source || 'YY';
    source.placeholder = '选择或输入新来源';
    source.setAttribute('aria-label', `第${number}题来源`);
    source.setAttribute('list', 'source-tags');
    sourceLabel.append(source);
    const addSource = document.createElement('button');
    addSource.type = 'button';
    addSource.className = 'source-add';
    addSource.textContent = '＋ 新建来源';
    addSource.addEventListener('click', () => {
      const name = prompt('输入新来源标签名称');
      if (!name || !name.trim()) return;
      source.value = name.trim();
      saveDraft();
    });

    const difficultyLabel = document.createElement('label');
    difficultyLabel.textContent = '难度';
    const difficulty = document.createElement('select');
    difficulty.setAttribute('aria-label', `第${number}题难度`);
    difficulties.forEach(level => {
      const option = document.createElement('option');
      option.value = level;
      option.textContent = level;
      difficulty.append(option);
    });
    difficulty.value = difficulties.includes(current.difficulty) ? current.difficulty : '待评估';
    difficultyLabel.append(difficulty);

    const status = document.createElement('span');
    status.className = 'entry-status';
    const confirm = document.createElement('button');
    confirm.type = 'button';
    confirm.textContent = '确认入库';

    function updateStatus() {
      const state = saved[number]?.status || '待审核';
      status.textContent = `状态：${state}`;
      confirm.textContent = state === '已入库' ? '退回审核' : '确认入库';
      card.dataset.status = state;
      const display = card.querySelector('.source-display');
      if (display) display.textContent = saved[number]?.source || 'YY';
    }
    function saveDraft() {
      const state = saved[number]?.status || '待审核';
      const sourceName = source.value.trim();
      if (sourceName && !sourceTags.includes(sourceName)) {
        sourceTags.push(sourceName);
        renderSourceOptions();
      }
      saved[number] = { category: category.value.trim(), difficulty: difficulty.value, source: sourceName, status: state };
      persist();
      updateStatus();
    }
    category.addEventListener('change', saveDraft);
    difficulty.addEventListener('change', saveDraft);
    source.addEventListener('change', saveDraft);
    confirm.addEventListener('click', () => {
      saveDraft();
      if (saved[number].status === '已入库') {
        saved[number].status = '待审核';
      } else {
        if (!saved[number].category) { category.focus(); alert('请先填写题目分类'); return; }
        if (!saved[number].source) { source.focus(); alert('请先选择或创建来源标签'); return; }
        if (saved[number].difficulty === '待评估') { difficulty.focus(); alert('请先选择题目难度'); return; }
        if (solution?.review) { alert(`该题答案仍需人工复核：${solution.reviewReason}`); return; }
        saved[number].status = '已入库';
      }
      persist();
      updateStatus();
    });
    controls.append(categoryLabel, sourceLabel, addSource, difficultyLabel, status, confirm);
    card.append(controls);
    updateStatus();
  });
})();
