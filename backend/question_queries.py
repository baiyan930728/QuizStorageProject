"""Bounded read-only question list queries; no recognition/solution dependencies."""
from urllib.parse import parse_qs


def question_page(db, query):
    filters = parse_qs(query)
    def value(key):
        return filters.get(key, [''])[0]
    def integer(key, default, maximum):
        raw = value(key)
        if not raw:
            return default
        if not raw.isascii() or not raw.isdigit() or len(raw) > 9 or not 1 <= int(raw) <= maximum:
            raise ValueError('页码、每页数量或标签参数无效')
        return int(raw)
    page = integer('page', 1, 100000000)
    size = integer('page_size', 25, 100)
    visible = 'NOT EXISTS (SELECT 1 FROM upload_deletions d WHERE d.upload_id=q.batch_id)'
    conditions, args = [visible], []
    for key, column in (('batch_id','q.batch_id'),('source','q.source'),('difficulty','q.difficulty')):
        if value(key):
            conditions.append(column+'=?'); args.append(value(key))
    if value('primary'):
        conditions.append('EXISTS (SELECT 1 FROM question_tags qt JOIN tags t ON t.id=qt.tag_id WHERE qt.question_id=q.id AND qt.is_primary=1 AND t.name=?)')
        args.append(value('primary'))
    if value('tag_id'):
        conditions.append('EXISTS (SELECT 1 FROM question_tags qt WHERE qt.question_id=q.id AND qt.tag_id=?)')
        args.append(integer('tag_id', 0, 2147483647))
    keyword = value('q').strip()
    if len(keyword) > 100:
        raise ValueError('题干搜索词最多100个字符')
    if keyword:
        conditions.append("q.stem_html LIKE ? ESCAPE '\\'")
        args.append('%'+keyword.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%')
    where = ' WHERE '+' AND '.join(conditions)
    # Keep count, page and page-local tags in one read snapshot.
    db.execute('BEGIN')
    try:
        library = db.execute('SELECT COUNT(*) FROM questions q WHERE '+visible).fetchone()[0]
        total = db.execute('SELECT COUNT(*) FROM questions q'+where,args).fetchone()[0] if len(conditions)>1 else library
        pages = max(1,(total+size-1)//size)
        page = min(page,pages)
        # Resolve only cheap row identities before joining/reading large question bodies.
        selected = [r[0] for r in db.execute('SELECT q.rowid FROM questions q'+where+
            ' ORDER BY q.batch_id,q.number LIMIT ? OFFSET ?',[*args,size,(page-1)*size])]
        records = db.execute('''SELECT q.id,q.batch_id,q.number,q.source,q.topic,q.difficulty,
            q.stem_html,q.figure_html,q.answer_html,q.paper_image,q.status,q.version,
            n.data_json AS numbering_json FROM questions q
            LEFT JOIN question_numbering n ON n.question_id=q.id
            WHERE q.rowid IN ('''+','.join('?' for _ in selected)+') ORDER BY q.batch_id,q.number',selected).fetchall() if selected else []
        tags = {}
        if records:
            ids = [r['id'] for r in records]
            for r in db.execute('SELECT question_id,tag_id FROM question_tags WHERE question_id IN ('+','.join('?' for _ in ids)+')',ids):
                tags.setdefault(r[0],[]).append(r[1])
        import json
        from paper_structure import NUMBERING_FIELDS
        items=[]
        for r in records:
            item={k:r[col] for k,col in [('id','id'),('batchId','batch_id'),('number','number'),
                ('source','source'),('topic','topic'),('difficulty','difficulty'),('stemHtml','stem_html'),
                ('figureHtml','figure_html'),('answerHtml','answer_html'),('paperImage','paper_image'),
                ('status','status'),('version','version')]}
            if r['numbering_json']:
                item.update({k:v for k,v in json.loads(r['numbering_json']).items() if k in NUMBERING_FIELDS})
            item['tagIds']=tags.get(r['id'],[])
            items.append(item)
        return dict(items=items,total=total,libraryTotal=library,page=page,pageSize=size,totalPages=pages)
    finally:
        db.rollback()  # Ends the read snapshot without writing anything.
