# QuizStorageProject

小学奥数题库与考试报告系统。现有原型已接入第一版 Python/SQLite 题库服务。

## 运行题库服务

需要 Python 3.11 或更新版本，不需安装第三方包。在仓库根目录执行：

Windows 上也可直接双击仓库根目录的 `启动服务.cmd`；首次启动会要求设置管理员密码。服务在后台运行，双击 `关闭服务.cmd` 可安全关闭。启动日志位于 `data/server.log`。
如果之前在黑色终端里手动运行了旧版服务，先在那个窗口按 `Ctrl+C` 关闭，再双击启动脚本；关闭脚本仅管理它自己启动的后台服务。

```powershell
python backend/server.py init-admin --user admin
python backend/server.py serve --host 127.0.0.1 --port 8000
```

第一次运行会提示设置至少 12 位的管理员密码，数据库自动创建在 `data/quiz.sqlite3`。现有本机数据库已配置管理员 `admin`；需更换密码时运行 `python backend/server.py set-password --user admin`，命令会安全提示输入新密码。打开 `http://127.0.0.1:8000/登录.html`，从网页登录。YW-2 页面的一键入库按钮在此地址下写入 SQLite；打开本地 HTML 文件时仍使用原来的浏览器本地存储演示。入库后点击“查看共享题库”可检索、编辑题干与解析并查看版本记录。

增加教师账号：

```powershell
python backend/server.py add-user --user teacher1 --role teacher
```

教师可读取共享题库；管理员可批量导入与修改。题库预置八个一级类：计算、几何、行程、数论、计数、杂题、应用题、材料题。每类下预置常用二级标签，管理员可以在题库页面新增二级标签，为题目选择一个一级类和多个二级标签。旧题目按原知识点字段迁移；新批次导入时也按该字段初始化标签，管理员可再调整。题目保留稳定 ID、批次、来源、分类、难度、MathML、图形、答案、解析和原页定位。批量导入为事务操作，重复 ID 不重复插入；编辑要求提交原版本号，避免覆盖他人的修改。修改记录在 `revisions` 表中。

测试命令：`python -m unittest discover -s backend -p 'test_*.py'`。

当前默认仅监听本机。跨电脑使用需将服务部署到可访问的服务器，并在前面配置 HTTPS 反向代理。登录使用 HttpOnly 会话 Cookie，写入请求还需要 CSRF 校验；旧版 Basic 认证只为兼容早期调用保留，部署公网前应关闭。定期备份 `data/quiz.sqlite3`，以及原卷、图形等素材目录。数据库文件和密码文件不提交到 Git。SQLite 足以存储十万级题目，但并发写入、全文检索与批量任务增长时需增加索引、搜索组件或迁移至 PostgreSQL。

## 当前内容

- `prototype/YW-2手写答案融合样例.html`：完整题干、MathML 公式、手写答案融合结果、分类与难度、本地批量入库演示。
- `prototype/YY-1完整录入样例.html`：另一套试卷的录入、图形与公式展示样例。
- `prototype/YY1-奥数知识库.js`、`prototype/YY1-入库标注.js`：知识点标签和入库标注逻辑。
- `prototype/题库校对台.html`、`prototype/index.html`：早期题库与报告中心界面原型。
- `prototype/手写答案融合规则.md`：题目与手写解析配对、校验和审核规则。

在浏览器中打开以上 HTML 可查看原型。页面使用相邻目录中的图片、SVG、JSON 和 JS 文件，移动单个 HTML 文件会使素材路径失效。

## 当前边界

PDF/OCR、手写答案识别、题目切分和数学校验尚未封装成可重复执行的自动导入流水线。当前后端负责保存已核对好的题目及编辑历史；原始 PDF 导入仍是下一阶段。

## 迁移说明

`prototype/` 从旧工作区 `C:\Users\lzy\Documents\Codex\2026-11-27\ai-excel-excel-codex-codex-codex-2\outputs` 复制而来。旧文件保留，迁移不删除原内容。原始试卷 PDF 位于用户提供的 D 盘其他目录，不在本仓库内。

后续开发与提交以 `D:\CodexWorkSpace\QuizSorageProject` 为默认工作目录。仅在用户明确要求时推送 GitHub。
