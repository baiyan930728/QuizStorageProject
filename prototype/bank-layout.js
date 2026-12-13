// Visual shell only. The existing question and permission handlers remain intact.
const sidebar = document.createElement('aside');
sidebar.className = 'bank-sidebar';
sidebar.innerHTML = `<a class="bank-brand" href="题库管理.html"><span class="brand-mark">◈</span><span><strong>知芽学情</strong><small>老师工作台</small></span></a>
  <div class="side-label">工作空间</div>
  <nav aria-label="主导航">
    <a href="题库管理.html" class="side-link">▦　工作概览</a>
    <a href="题库管理.html" class="side-link active">▤　真题题库</a>
    <a href="资料上传.html" class="side-link">⇧　资料上传</a>
    <a href="权限管理.html" class="side-link" id="sidebarAdmin">⚙　权限管理</a>
  </nav>`;
document.body.prepend(sidebar);
const main = document.querySelector('main.wrap');
main.classList.add('bank-main');
const breadcrumb = document.createElement('div');
breadcrumb.className = 'bank-breadcrumb';
breadcrumb.textContent = '老师工作台　 /　 真题题库';
main.prepend(breadcrumb);
const [introCard, filterCard, tagCard, listCard] = main.querySelectorAll(':scope > section.card');
const bankLayout = document.createElement('div');
bankLayout.className = 'bank-content-layout';
const bankResults = document.createElement('div');
bankResults.className = 'bank-results';
main.insertBefore(bankLayout, filterCard);
bankLayout.append(tagCard, bankResults);
bankResults.append(filterCard, listCard);
const bankPager = document.querySelector('.bank-pager');
if(bankPager)bankResults.append(bankPager);
tagCard.classList.add('bank-type-directory');
tagCard.querySelector('h2').textContent = '题目类型';
document.querySelector('.toolbar a[href="资料上传.html"]')?.classList.add('nav-action','upload-action');
document.getElementById('adminLink')?.classList.add('nav-action');
document.querySelector('.toolbar a[href="YW-2手写答案融合样例.html"]')?.classList.add('nav-action');
const adminLink = document.getElementById('adminLink');
const sideAdmin = document.getElementById('sidebarAdmin');
const observer = new MutationObserver(() => { sideAdmin.hidden = adminLink.hidden; });
observer.observe(adminLink, {attributes:true,attributeFilter:['hidden']});
sideAdmin.hidden = adminLink.hidden;
