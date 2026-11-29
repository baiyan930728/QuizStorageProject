# QuizStorageProject

小学奥数题库与考试报告系统。现有原型已接入第一版 Python/SQLite 题库服务。

## 运行题库服务

需要 Python 3.11 或更新版本。首次运行先在仓库根目录安装依赖：`python -m pip install -r requirements.txt`。PDF 与照片识别还需命令行可调用 `pdftotext`、`ocrmypdf`、`tesseract`，并安装 Tesseract 的 `chi_sim` 和 `eng` 语言包。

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

教师可读取共享题库与上传记录；只有管理员能上传、修改题目、确认入库和管理教师账号。管理员在“权限管理”页可创建、停用教师账号或重置教师密码。题库预置八个一级类：计算、几何、行程、数论、计数、杂题、应用题、材料题。每类下预置常用二级标签，管理员可以在题库页面新增二级标签，为题目选择一个一级类和多个二级标签。旧题目按原知识点字段迁移；新批次导入时也按该字段初始化标签，管理员可再调整。题目保留稳定 ID、批次、来源、分类、难度、MathML、图形、答案、解析和原页定位。批量导入为事务操作，重复 ID 不重复插入；编辑要求提交原版本号，避免覆盖他人的修改。修改记录在 `revisions` 表中。

“资料上传”页支持 PDF、DOCX、PNG、JPG、WEBP 和 TIFF，题目卷与答案卷可以单独上传或同时上传，每份不超过 30 MB。同传时仅按唯一题号配对，题干始终来自题目卷；无对应题号或题号重复时标记人工核对。仅传答案卷时草稿题干留空，AI 只有识别到明确完整的题干才填写，否则须管理员补全。服务器保存两份原件和逐页图像。双页拼版 PDF 会先拆成左右页；扫描版优先尝试 `ocrmypdf`，仍不可读的页面使用 Tesseract。几何、公式和 OCR 异常会标记复核；管理员可展开两份原页、裁剪题图、编辑 MathML、补充答案与解析，逐题或整批入库。整批入库要求每道题已确认且题干、答案、解析完整。

本机 Codex 辅助入库：先安装 Codex CLI 并用当前 Windows 用户运行 `codex login`，再双击 `启动服务.cmd`。服务启动时检查登录状态；接通后，管理员点击网页“上传并生成草稿”会自动排队处理本批题，网页可刷新查看逐题进度，亦可用“用 Codex 重新处理本批”重试。后台按同页少量题目调用 `codex exec`，传入原卷及答案卷页面，参照本机 `olympiad-math` skill 生成分类、难度、题干、MathML 答案与解析。有答案卷时优先沿用可辨认且正确的原解析思路；解析分成短段。结果始终是待审核草稿，管理员核对原页、公式、图形和答案后才能入库。模型处理时间、额度和实际效果取决于登录账户与当前任务；95% 沿用原解法是教学目标，不是自动保证值。上传文件会由本机 Codex 发送至其模型服务。

若本机没有已登录的 Codex CLI，仍可选用原来的 API 模式：在服务器环境设置 `OPENAI_API_KEY` 和 `QUIZ_AI_MODEL` 后，新批次上传会在后台生成建议。两种方式都未配置时仅可上传与人工编辑。远程服务器部署需要单独配置可用的 Codex 登录环境或 API 模式，不能沿用本机桌面登录。

测试命令：`python -m unittest discover -s backend -p 'test_*.py'`。

当前默认仅监听本机。跨电脑使用需将服务部署到可访问的服务器，并在前面配置 HTTPS 反向代理。登录使用 HttpOnly 会话 Cookie，写入请求还需要 CSRF 校验；旧版 Basic 认证只为兼容早期调用保留，部署公网前应关闭。定期备份 `data/quiz.sqlite3` 和 `data/uploads/`。数据库文件、上传原件和密码文件不提交到 Git。SQLite 足以存储十万级题目，但并发写入、全文检索与批量任务增长时需增加索引、搜索组件或迁移至 PostgreSQL。

## 当前内容

- `prototype/YW-2手写答案融合样例.html`：完整题干、MathML 公式、手写答案融合结果、分类与难度、本地批量入库演示。
- `prototype/YY-1完整录入样例.html`：另一套试卷的录入、图形与公式展示样例。
- `prototype/YY1-奥数知识库.js`、`prototype/YY1-入库标注.js`：知识点标签和入库标注逻辑。
- `prototype/题库校对台.html`、`prototype/index.html`：早期题库与报告中心界面原型。
- `prototype/手写答案融合规则.md`：题目与手写解析配对、校验和审核规则。

在浏览器中打开以上 HTML 可查看原型。页面使用相邻目录中的图片、SVG、JSON 和 JS 文件，移动单个 HTML 文件会使素材路径失效。

## 当前边界

目前的导入识别结果始终是草稿。复杂公式、嵌入式 Word 公式、几何图与双栏版式仍可能需要重录或裁剪原图；旧版 `.doc` 请先转换成 `.docx`。手写答案自动配对、几何约束重绘、答案的 SymPy 独立校验及报告中心尚未接入本轮网页流程。

## 迁移说明

`prototype/` 从旧工作区 `C:\Users\lzy\Documents\Codex\2026-11-27\ai-excel-excel-codex-codex-codex-2\outputs` 复制而来。旧文件保留，迁移不删除原内容。原始试卷 PDF 位于用户提供的 D 盘其他目录，不在本仓库内。

后续开发与提交以 `D:\CodexWorkSpace\QuizSorageProject` 为默认工作目录。仅在用户明确要求时推送 GitHub。
