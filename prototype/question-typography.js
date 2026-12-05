// Style Latin letters in question stems without changing formulas or option labels.
window.applyQuestionTypography = function (root) {
  for (const question of root.querySelectorAll('.draft .preview, .bank-main .question')) {
    const walker = document.createTreeWalker(question, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) {
      const node = walker.currentNode;
      if (/[A-Za-z]/.test(node.nodeValue) && !node.parentElement.closest('math, svg, .latin-letter, .choice-label')) nodes.push(node);
    }
    for (const node of nodes) {
      const value = node.nodeValue;
      const fragment = document.createDocumentFragment();
      const pattern = /[A-Za-z]+/g;
      let previous = 0;
      for (const match of value.matchAll(pattern)) {
        const index = match.index;
        fragment.append(document.createTextNode(value.slice(previous, index)));
        const next = value.slice(index + match[0].length);
        const option = /^[A-D]$/.test(match[0]) && /^[、.．:：)）]/.test(next)
          && (!value.slice(0, index).trim() || /[\s（(]/.test(value[index - 1] || ''));
        const span = document.createElement('span');
        span.className = option ? 'choice-label' : 'latin-letter';
        span.textContent = match[0];
        fragment.append(span);
        previous = index + match[0].length;
      }
      fragment.append(document.createTextNode(value.slice(previous)));
      node.replaceWith(fragment);
    }
  }
};
